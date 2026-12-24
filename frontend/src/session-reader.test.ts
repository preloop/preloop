import { expect } from '@open-wc/testing';
import {
  querySessions,
  readSessionTurns,
  resolveSession,
  sessionViews,
  type SavedSessionView,
  type SessionRow,
  type TurnWindow,
} from './session-reader-api';
import {
  matchSessionNames,
  mergeSessions,
  mergeTurns,
  renameSessionView,
  SessionReads,
} from './session-reader-data';
import {
  mockApi,
  signInForTest,
  type MockApi,
} from './test-helpers/capability-api';
import { sessionTitle } from './utils/session-title';

const location = {
  multiplexer: 'herdr' as const,
  tab_label: ' api\u0001-fixes ',
};
const scope = {
  account: 'example',
  signedIn: 'user',
  effectiveUser: 'user',
  scope: 'own',
  accessRevision: '1',
};
const query = '/api/v1/sessions/query';
const saved = '/api/v1/runtime-sessions/search/saved';

describe('session title', () => {
  it('uses only a safe, current herdr label and the subject', () => {
    const row = {
      title: 'Check retries',
      terminal_location: {
        ...location,
        terminal_title: 'pane',
        tab_id: 'secret',
      },
    };
    expect(sessionTitle(row)).to.equal('api-fixes · Check retries');
    row.terminal_location.tab_label = 'Renamed';
    expect(sessionTitle(row)).to.equal('Renamed · Check retries');
    row.terminal_location.tab_label = ' \u202e ';
    expect(sessionTitle(row)).to.equal(row.title);
    expect(sessionTitle({ title: row.title })).to.equal(row.title);
    expect(
      sessionTitle({
        title: row.title,
        terminal_location: { ...location, multiplexer: 'other' as 'herdr' },
      })
    ).to.equal(row.title);
    expect(
      sessionTitle({
        title: row.title,
        terminal_location: { ...location, tab_label: null },
      })
    ).to.equal(row.title);
  });
});

describe('session reader data', () => {
  let api: MockApi;
  beforeEach(() => signInForTest());
  afterEach(() => {
    api?.restore();
    localStorage.clear();
  });

  it('keeps queries out of URLs and requests bounded windows for the exact target', async () => {
    api = mockApi({ fallback: { status: 200, body: {} } });
    await querySessions({ query: 'words', cursor: 'next' });
    await resolveSession('thread-1');
    await readSessionTurns({ runtime_session_id: 'one' }, { around: 'focus' });
    await readSessionTurns({ conversation_id: 'two' }, { changed_since: 7 });
    const [call] = api.callsTo(query);
    expect(call.search).to.equal('');
    expect(call.body).to.deep.equal({
      query: 'words',
      cursor: 'next',
      limit: 50,
    });
    expect(api.callsTo('/api/v1/sessions/resolve')[0].search).to.equal(
      '?session_id=thread-1'
    );
    expect(
      api.callsTo('/api/v1/runtime-sessions/one/turns')[0].search
    ).to.equal('?limit=50&around=focus');
    expect(
      api.callsTo('/api/v1/flow-conversations/two/turns')[0].search
    ).to.equal('?limit=50&changed_since=7');
  });

  it('coalesces reads, aborts old text and clears titles on access change', async () => {
    api = mockApi({
      routes: [
        {
          path: query,
          method: 'POST',
          body: { items: [{ title: 'visible' }] },
        },
      ],
    });
    const reads = new SessionReads(scope);
    const skipped = reads
      .list({ query: 'a' }, 500)
      .fresh.catch((error) => error.name);
    const request = reads.list({ query: 'ab' });
    expect(request.fresh).to.equal(reads.list({ query: 'ab' }).fresh);
    await request.fresh;
    expect(await skipped).to.equal('AbortError');
    expect(api.callsTo(query)).to.have.length(1);
    const warm = reads.list({ query: 'ab' });
    expect(warm.cached?.value.items[0].title).to.equal('visible');
    const obsolete = warm.fresh.catch((error) => error.name);
    reads.setScope({ ...scope, accessRevision: '2' });
    expect(await obsolete).to.equal('AbortError');
    const cold = reads.list({ query: 'ab' });
    expect(cold.cached).to.equal(undefined);
    await cold.fresh;
  });

  it('evicts cached titles on refusal and cancels live reads on a target switch', async () => {
    api = mockApi({
      routes: [
        {
          path: query,
          method: 'POST',
          body: { items: [{ title: 'authorized' }] },
        },
        { path: /\/turns$/, body: { items: [] } },
      ],
      fallback: { status: 403, body: {} },
    });
    const reads = new SessionReads(scope);
    await reads.list({}).fresh;
    const failure = await reads
      .summary('removed')
      .fresh.catch((reason) => reason.status);
    expect(failure).to.equal(403);
    const cold = reads.list({});
    expect(cold.cached).to.equal(undefined);
    await cold.fresh;
    const prior = reads
      .turns({ runtime_session_id: 'one' }, { changed_since: 2 })
      .fresh.catch((reason) => reason.name);
    await reads.turns({ runtime_session_id: 'two' }).fresh;
    expect(await prior).to.equal('AbortError');
  });

  it('keeps bounded turn context and points paging at the retained edge', () => {
    const page = (first: number, count: number): TurnWindow =>
      ({
        items: Array.from({ length: count }, (_, index) => ({
          id: String(index + first),
          turn: index + first,
        })),
        watermark: 1,
        latest_seq: 1,
      }) as TurnWindow;
    const forward = mergeTurns(page(1, 150), page(151, 50));
    expect(forward.items).to.have.length(150);
    expect(forward.next_before).to.equal('51');
    const back = mergeTurns(forward, page(1, 50), true);
    expect(back.next_after).to.equal('150');
    expect(back.items[0].turn).to.equal(1);
    expect(mergeTurns(back, { ...page(1, 0), reset: true }).items).to.be.empty;
  });

  it('negotiates both saved formats for every view operation', async () => {
    api = mockApi({ fallback: { status: 200, body: {} } });
    const signal = new AbortController().signal;
    const draft = {
      name: 'Current',
      query: '',
      filters: { version: 2, state: 'live' },
      visibility: 'account',
    } as const;
    await sessionViews.list(50);
    await sessionViews.get('one');
    await sessionViews.create(draft);
    await sessionViews.update('one', { name: 'Updated' });
    await sessionViews.run('one', 'next');
    await sessionViews.run('two', undefined, signal, 50);
    await sessionViews.preview(
      { saved_search_id: 'one', draft },
      'peer',
      signal
    );
    await sessionViews.remove('one');
    const calls = api.calls.filter((call) => call.path.startsWith(saved));
    expect(calls).to.have.length(8);
    for (const call of calls) {
      expect(
        new URLSearchParams(call.search).get('max_filters_version')
      ).to.equal('2');
    }
    expect(new URLSearchParams(calls[0].search).get('offset')).to.equal('50');
    expect(calls[4].body).to.deep.equal({
      limit: 50,
      cursor: 'next',
      nest: true,
    });
    expect(calls[5].body).to.deep.equal({
      limit: 50,
      offset: 50,
      nest: true,
    });
  });

  it('defaults to private and rolls back a colliding label', async () => {
    api = mockApi({
      routes: [
        { path: saved, method: 'POST', body: {} },
        { path: saved + '/one', method: 'PATCH', status: 409 },
      ],
    });
    await sessionViews.create({
      name: 'Live',
      query: '',
      filters: { version: 2, state: 'live' },
    });
    expect(api.callsTo(saved)[0].body).to.include({ visibility: 'private' });
    const labels: string[] = [];
    const error = await renameSessionView(
      { id: 'one', name: 'Live' } as SavedSessionView,
      'Existing',
      (view) => labels.push(view.name)
    ).catch((reason) => reason.status);
    expect(error).to.equal(409);
    expect(labels).to.deep.equal(['Existing', 'Live']);
  });

  it('reconciles typed aliases and patches partial turns only once', () => {
    const unbound = {
      id: 'thread-1',
      title: 'Check',
      conversation_id: '1',
      terminal_location: location,
    } as SessionRow;
    const bound = { ...unbound, id: 'runtime', runtime_session_id: 'runtime' };
    expect(mergeSessions([unbound], [bound])).to.deep.equal([bound]);
    expect(matchSessionNames([bound], 'FIXES')).to.deep.equal([bound]);
    const old = {
      watermark: 1,
      items: [{ id: 'one', answer: 'Part' }],
    } as TurnWindow;
    const next = {
      watermark: 2,
      items: [{ id: 'one', answer: 'Done' }],
    } as TurnWindow;
    const merged = mergeTurns(old, next);
    expect(merged.items).to.deep.equal(next.items);
    expect(mergeTurns(merged, old)).to.equal(merged);
  });
});
