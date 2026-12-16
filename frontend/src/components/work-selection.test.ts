import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import {
  WorkSelection,
  type WorkSelectionDialog,
  type WorkDialogOptions,
} from './work-selection';
import type { WorkItemOutcome, WorkSelectionRequest } from '../run-groups-api';

function json(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function item(target_id: string, outcome: WorkItemOutcome = 'eligible') {
  return {
    target_id,
    outcome,
    name: 'Scheduled flow ' + target_id,
    subject: 'Review change ' + target_id,
    reason: null,
  };
}
const preview = {
  id: 'review',
  kind: 'flow',
  action: 'pause',
  eligible_count: 2,
  blocked_count: 1,
  already_count: 0,
  changed_count: 0,
  items_preview: [item('a'), item('b'), item('c', 'blocked')],
  next_cursor: null,
};
const progress = {
  id: 'review',
  state: 'applied',
  counts: {
    eligible: 2,
    applied: 1,
    rejected: 1,
    failed: 0,
    changed: 0,
    blocked: 1,
    already: 0,
  },
};

function request(ids: string[]): WorkSelectionRequest {
  return {
    kind: 'flow',
    action: 'pause',
    scope: { type: 'ids', ids },
    exclude_ids: [],
  };
}

describe('Work selection review and receipts', () => {
  let dialog: WorkSelectionDialog;
  let trigger: HTMLButtonElement;
  let root: ShadowRoot;
  let options: WorkDialogOptions;
  let calls: Array<{ path: string; body?: string }>;
  let respond: (url: URL, body: string) => Response | Promise<Response>;
  const button = (selector: string) =>
    root.querySelector<HTMLButtonElement>(selector)!;
  const click = (selector: string) => button(selector).click();
  const shown = async (selector: string): Promise<void> => {
    await waitUntil(() => !!root.querySelector(selector));
  };
  const text = () => root.textContent!.replace(/\s+/g, ' ');
  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-only');
    calls = [];
    respond = (url) =>
      url.pathname.endsWith('/preview')
        ? json(preview)
        : url.pathname.endsWith('/items')
          ? json({
              items: [
                item('b', url.searchParams.get('outcome') as WorkItemOutcome),
              ],
              next_cursor: null,
            })
          : json(progress);
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (!url.pathname.includes('/work-selections')) return json({});
      calls.push({ path: url.pathname, body: init?.body?.toString() });
      return respond(url, String(init?.body));
    });
    options = {
      kind: 'flow',
      action: 'pause',
      verb: 'Pause',
      noun: { one: 'flow', many: 'flows' },
      title: 'Pause flows',
      sentence: 'Runs already in progress will finish.',
      scopes: [
        {
          id: 'ids',
          count: 3,
          label: 'Selected',
          request: () => request(['a', 'b', 'c']),
        },
      ],
      retry: request,
    };
    trigger = await fixture(html`<button>Pause</button>`);
    dialog = await fixture(
      html`<work-selection-dialog></work-selection-dialog>`
    );
    root = dialog.shadowRoot!;
    trigger.focus();
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('distinguishes all, group and explicit ids with exclusions', () => {
    const selection = new WorkSelection();
    selection.selectAll(64, 'scheduled');
    selection.toggle('a', 'A', 'one', 'scheduled');
    expect(selection.size).to.equal(63);
    expect(selection.has('a', 'one')).to.be.false;
    selection.selectGroup(
      { by: 'state', key: 'paused', label: 'Paused', count: 3 },
      'current'
    );
    expect(selection.canToggle('other')).to.be.false;
    expect(selection.excluded.size).to.equal(0);
    selection.clear();
    selection.toggle('a', 'A', 'one', 'current');
    expect([...selection.ids.keys()]).to.deep.equal(['a']);
  });

  it('reviews the selected scope and exclusions, and returns focus after Done', async () => {
    options.scopes = [
      {
        id: 'page',
        label: 'This page',
        count: 1,
        request: () => request(['a']),
      },
      {
        id: 'all',
        count: 63,
        label: 'All matching',
        request: () => ({
          ...request([]),
          scope: {
            type: 'query',
            group: null,
            filters: { state: 'scheduled' },
          },
          exclude_ids: ['c'],
        }),
      },
    ];
    options.excluded = ['Scheduled flow c'];
    const done = sinon.spy();
    dialog.open({ ...options, done }, trigger);
    await shown('.choice');
    expect(text()).to.include('Excluded');
    expect(calls).to.be.empty;
    root.querySelectorAll('input')[1].click();
    await dialog.updateComplete;
    click('.primary');
    await shown('.confirm');
    expect(JSON.parse(calls[0].body!).exclude_ids).to.deep.equal(['c']);
    expect(text()).to.include('3 of 63 selected flows still match');
    expect(
      button('.confirm').textContent!.trim().replace(/\s+/g, ' ')
    ).to.equal('Pause 2 flows');
    click('.confirm');
    click('.confirm');
    await shown('.receipts');
    expect(calls.filter((c) => c.path.endsWith('/apply'))).to.have.length(1);
    expect(
      root.querySelector('.receipts')!.getAttribute('data-outcome')
    ).to.equal('rejected');
    expect(text()).to.include('Some changes failed. Retry these only.');
    click('.primary');
    await waitUntil(() => done.calledOnce);
    expect(document.activeElement).to.equal(trigger);
  });

  it('does not confirm a group that grew past the selected count', async () => {
    options.scopes = [
      {
        id: 'group',
        count: 2,
        label: 'Scheduled',
        request: () => ({
          ...request([]),
          scope: {
            type: 'query',
            group: { by: 'state', key: 'enabled' },
            filters: {},
          },
          exclude_ids: ['skip'],
        }),
      },
    ];
    dialog.open(options);
    await shown('.step-title');
    await waitUntil(() => text().includes('eligible'));
    expect(text()).to.include('Scheduled');
    expect(text()).to.include('1 excluded');
    expect(text()).to.include('Select again');
    expect(root.querySelector('.confirm')).not.to.exist;
    expect(calls.some((c) => c.path.endsWith('/apply'))).to.be.false;
  });

  it('returns an expired group to the list without repeating the query', async () => {
    const reselect = sinon.spy();
    dialog.open({
      ...options,
      reselect,
      scopes: [
        {
          id: 'group',
          label: 'Enabled',
          count: 3,
          request: () => ({
            ...request([]),
            scope: {
              type: 'query',
              group: { by: 'state', key: 'enabled' },
              filters: {},
            },
          }),
        },
      ],
    });
    await shown('.confirm');
    respond = () => json({ detail: 'expired' }, 409);
    click('.confirm');
    await waitUntil(() => text().includes('This review expired.'));
    expect(root.querySelector('.confirm')).not.to.exist;
    expect(button('.primary').textContent).to.include('Select again');
    click('.primary');
    expect(reselect.calledOnce).to.be.true;
    expect(calls.filter((c) => c.path.endsWith('/preview'))).to.have.length(1);
  });

  it('refuses stale scope and ignores stale preview replies after reopening', async () => {
    let settle!: (r: Response) => void;
    respond = () => new Promise((resolve) => (settle = resolve));
    dialog.open(options);
    await waitUntil(() => calls.length > 0);
    dialog.open({ ...options, stale: true });
    settle(json(preview));
    await shown('[role=alert]');
    expect(text()).to.include('Filters changed. Select again.');
    expect(button('.primary').disabled).to.be.true;
    expect(root.querySelector('.confirm')).not.to.exist;
  });

  it('requires a new review after expiry or changed revisions, even after a failed review', async () => {
    dialog.open(options);
    await shown('.confirm');
    respond = () => json({ detail: 'expired' }, 409);
    click('.confirm');
    await waitUntil(() => text().includes('This review expired.'));
    expect(root.querySelector('.confirm')).not.to.exist;
    respond = () => json({}, 503);
    click('.primary');
    await waitUntil(() => text().includes('Could not review'));
    expect(root.querySelector('.confirm')).not.to.exist;
    respond = () => json({ ...preview, changed_count: 1 });
    click('.primary');
    await waitUntil(() =>
      text().includes('Some flows changed. Review the list again.')
    );
    respond = () => json(preview);
    click('.primary');
    await shown('.confirm');
  });

  it('resumes with the same key after a disconnect and preserves applied rows', async () => {
    dialog.open(options);
    await shown('.confirm');
    const base = respond;
    respond = () => {
      throw new TypeError('Disconnected');
    };
    click('.confirm');
    await waitUntil(() => text().includes('Could not confirm the change.'));
    respond = base;
    click('.confirm');
    await shown('.receipts');
    const writes = calls.filter((c) => c.path.endsWith('/apply'));
    expect(writes).to.have.length(2);
    expect(writes[1].body).to.equal(writes[0].body);
    expect(calls.some((c) => c.path.endsWith('/review'))).to.be.true;
  });

  it('reads the result of a lost response and retries only a complete rejected set', async () => {
    const base = respond;
    let unavailable = true;
    respond = (url, body) => {
      if (url.pathname.endsWith('/apply')) throw new TypeError('Disconnected');
      if (url.searchParams.get('outcome') === 'rejected') {
        if (unavailable) return json({}, 503);
        const first = !url.searchParams.has('cursor');
        return json({
          items: [item(first ? 'b' : 'd', 'rejected')],
          next_cursor: first ? 'next' : null,
        });
      }
      if (url.pathname.endsWith('/review'))
        return json({
          ...progress,
          counts: { ...progress.counts, rejected: 2, eligible: 3 },
        });
      return base(url, body);
    };
    dialog.open(options);
    await shown('.confirm');
    click('.confirm');
    await waitUntil(() => text().includes('Could not load receipts.'));
    click('.retry');
    await waitUntil(() => text().includes('Could not load the failed rows.'));
    expect(calls.filter((c) => c.path.endsWith('/preview'))).to.have.length(1);
    unavailable = false;
    click('.retry');
    await shown('.confirm');
    const writes = calls.filter((c) => c.path.endsWith('/preview'));
    expect(JSON.parse(writes[1].body!).scope).to.deep.equal({
      type: 'ids',
      ids: ['b', 'd'],
    });
  });

  it('pages frozen subjects, handles failed pages and blocks a changed scope at apply', async () => {
    let current = true;
    respond = () => json({ ...preview, next_cursor: 'next' });
    dialog.open({ ...options, isCurrent: () => current });
    await shown('.confirm');
    respond = () => json({}, 503);
    click('ul + button');
    await waitUntil(() => text().includes('Could not load more'));
    respond = () => json({ items: [item('last')], next_cursor: null });
    click('ul + button');
    await waitUntil(() => text().includes('Review change last'));
    current = false;
    click('.confirm');
    await waitUntil(() => text().includes('Filters changed.'));
    expect(calls.some((c) => c.path.endsWith('/apply'))).to.be.false;
  });

  it('clears private rows when access is lost', async () => {
    dialog.open(options);
    await shown('.confirm');
    respond = () => json({}, 403);
    click('.confirm');
    await waitUntil(() => text().includes('Check your access.'));
    expect(text()).not.to.include('Scheduled flow');
    expect(root.querySelector('.confirm')).not.to.exist;
  });

  it('uses only the server eligible count for Stop and offers Done on an empty preview', async () => {
    const runs: WorkDialogOptions = {
      ...options,
      kind: 'run',
      action: 'stop',
      title: 'Stop running work',
      verb: 'Stop',
      noun: { one: 'run', many: 'runs' },
      scopes: [
        {
          id: 'group',
          label: 'Group · Review work',
          count: 254,
          request: () => ({
            kind: 'run',
            action: 'stop',
            scope: {
              type: 'query',
              filters: { active_only: true },
              group: { by: 'flow', key: 'example' },
            },
            exclude_ids: [],
          }),
        },
      ],
    };
    respond = () => json({}, 503);
    dialog.open(runs);
    await shown('[role=alert]');
    expect(text()).not.to.include('254');
    respond = () =>
      json({
        ...preview,
        kind: 'run',
        action: 'stop',
        items_preview: [],
        eligible_count: 0,
        blocked_count: 0,
      });
    click('.primary');
    await shown('.confirm');
    expect(text()).to.include('No eligible attempts to stop');
    expect(button('.confirm').textContent?.trim()).to.equal('Done');
    click('.confirm');
    await waitUntil(() => !root.querySelector('.confirm'));
    expect(calls.some((c) => c.path.endsWith('/apply'))).to.be.false;
  });
});
