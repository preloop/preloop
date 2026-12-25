import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { getUserProfile, invalidateUserProfileCache } from '../../api';
import { runtimeSessionPathRedirect } from '../../utils/runtime-session-route';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  loadNavigation,
  resetConsolePreferencesForTest,
  setConsoleFramesAvailable,
} from '../../utils/console-preferences';
import './worker-results-view';
import type { WorkerResultsView } from './worker-results-view';

const child = {
  id: 'run',
  spawn_id: 'run',
  parent_session_id: 'parent',
  task: 'Review changes',
  exited: true,
  outcome: {
    state: 'needs_owner',
    question: 'Which branch?',
    pull_requests: [
      'javascript:alert(1)',
      'https://user@example.com',
      'https://example.com/pull/42',
    ],
  },
};

describe('Worker results', () => {
  beforeEach(() => {
    localStorage.setItem('accessToken', 'fixture');
  });
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('links unclaimed runs to the exact parent tree node and filters server-side', async () => {
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json({ items: [child], has_more: true }));
    const view = await fixture<WorkerResultsView>(
      html`<worker-results-view></worker-results-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => !!root.querySelector('article'));
    const links = root.querySelectorAll('a');
    expect(links.length).to.equal(2);
    expect(links[0].pathname).to.equal('/console/runtime-sessions/parent');
    expect(runtimeSessionPathRedirect('parent', links[0].search)).to.equal(
      '/console/runtime-sessions?spawn_id=run&sessionId=parent'
    );
    expect(links[1].rel).to.include('noopener');
    root
      .querySelector<HTMLElement>('nav:last-child sl-button:last-child')!
      .click();
    await waitUntil(() => fetch.callCount === 2);
    expect(String(fetch.lastCall.args[0])).to.include('offset=20');
    root.querySelectorAll<HTMLElement>('nav sl-button')[1].click();
    await waitUntil(() => fetch.callCount === 3);
    expect(String(fetch.lastCall.args[0])).to.include(
      'offset=0&result=exceptions'
    );
  });

  it('filters with one result menu that carries the counts in the new frame', async () => {
    const cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'operator',
      account: 'account',
      scope: 'account',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    const fetch = sinon.stub(window, 'fetch').callsFake(async (input) =>
      String(input).includes('/counts')
        ? Response.json({
            counts: { all: 12, exceptions: 3, needs_owner: 1 },
          })
        : Response.json({ items: [child], has_more: false })
    );
    try {
      const view = await fixture<WorkerResultsView>(
        html`<worker-results-view></worker-results-view>`
      );
      const root = view.shadowRoot!;
      await waitUntil(() => !!root.querySelector('article'));
      expect(!!root.querySelector('nav[aria-label="Filter results"]')).to.equal(
        false
      );
      await waitUntil(
        () =>
          !!root
            .querySelector<HTMLSelectElement>('select[aria-label="Results"]')
            ?.options[0]?.textContent?.includes('12'),
        'result menu with counts',
        { timeout: 2000 }
      );
      const select = root.querySelector<HTMLSelectElement>(
        'select[aria-label="Results"]'
      )!;
      expect(
        [...select.options].map((o) => o.textContent!.trim())
      ).to.deep.equal([
        'All results · 12',
        'Exceptions · 3',
        'Needs owner · 1',
        'Failed · 0',
        'Ended without outcome · 0',
        'Clean · 0',
        'Stopped · 0',
      ]);
      const before = fetch.callCount;
      select.value = 'exceptions';
      select.dispatchEvent(new Event('change'));
      await waitUntil(() =>
        fetch
          .getCalls()
          .slice(before)
          .some((call) => String(call.args[0]).includes('result=exceptions'))
      );
    } finally {
      setConsoleSession(null);
    }
  });

  it('explains a cold Classic list denial without offering a retry', async () => {
    sinon
      .stub(window, 'fetch')
      .resolves(Response.json({ detail: 'Private detail' }, { status: 403 }));
    const view = await fixture<WorkerResultsView>(
      html`<worker-results-view></worker-results-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('[role=alert]')!.textContent!.trim()).to.equal(
      'You cannot read these sessions. Ask an admin for access.'
    );
    expect(root.textContent).not.to.include('Try again');
    expect(
      root.querySelector('article, a, nav[aria-label="Result pages"]')
    ).to.equal(null);
  });

  it('keeps a refused spawn lookup generic', async () => {
    sinon
      .stub(window, 'fetch')
      .resolves(Response.json({ detail: 'Private detail' }, { status: 403 }));
    const view = await fixture<WorkerResultsView>(
      html`<worker-results-view
        sessionId="parent"
        spawnId="run"
      ></worker-results-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).to.include('Worker results unavailable.');
    expect(root.textContent).to.include('Try again');
    expect(root.textContent).not.to.include('Private detail');
    expect(root.querySelector('article, a')).to.equal(null);
  });

  it('withdraws Classic rows and ignores late replies without a preferences cache', async () => {
    let allowed = true;
    let hold = false;
    let finish!: (response: Response) => void;
    const page = () => Response.json({ items: [child], has_more: true });
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      if (String(input).endsWith('/auth/users/me'))
        return Response.json({
          id: 'reader',
          account_id: 'account',
          permissions: allowed ? ['view_runtime_sessions'] : [],
        });
      if (hold) return new Promise((resolve) => (finish = resolve));
      return page();
    });
    async function refresh(grant: boolean): Promise<void> {
      allowed = grant;
      invalidateUserProfileCache();
      await getUserProfile();
    }
    try {
      await refresh(true);
      const view = await fixture<WorkerResultsView>(
        html`<worker-results-view></worker-results-view>`
      );
      const root = view.shadowRoot!;
      await waitUntil(() => !!root.querySelector('article'));
      await refresh(false);
      await view.updateComplete;
      expect(root.querySelector('article')).to.equal(null);
      expect(root.querySelector('nav[aria-label="Result pages"]')).to.equal(
        null
      );
      await refresh(true);
      await waitUntil(() => !!root.querySelector('article'));
      hold = true;
      root.querySelector<HTMLElement>('nav sl-button')!.click();
      await waitUntil(() => !!finish);
      await refresh(false);
      finish(page());
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(root.querySelector('article')).to.equal(null);
      expect(root.textContent).to.include('You cannot read these sessions');
    } finally {
      invalidateUserProfileCache();
    }
  });

  describe('Worker pins', () => {
    const parent = '00000000-0000-4000-8000-000000000001';
    const start = location.href;
    let rows: () => Promise<Response>;
    let counts: () => Promise<Response>;
    let saved: boolean;
    let sessions: boolean;

    beforeEach(() => {
      history.replaceState(null, '', '?parent=' + parent + '&result=failed');
      saved = false;
      sessions = true;
      rows = async () => Response.json({ items: [], has_more: false });
      counts = async () => Response.json({ counts: { all: 0 } });
      sinon.stub(window, 'fetch').callsFake(async (input, init) => {
        expect(init?.method ?? 'GET').to.equal('GET');
        const path = new URL(String(input), location.href).pathname;
        if (path.endsWith('/console/me'))
          return Response.json({
            scope: 'test',
            new_console: true,
            revision: '1',
            pin_scope: 'personal',
            revealed: [],
            sections: {},
            pins: saved
              ? [
                  {
                    list: 'workers',
                    filters: { options: { parent, result: 'failed' } },
                  },
                ]
              : [],
          });
        if (path.endsWith('/console/navigation'))
          return Response.json({
            scope: 'test',
            permission_revision: '1',
            children: sessions ? { sessions: ['sessions'] } : {},
          });
        if (path.endsWith('/results/counts')) return counts();
        if (path.endsWith('/results')) return rows();
        throw new Error('Unexpected request');
      });
    });

    afterEach(() => {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
      history.replaceState(null, '', start);
    });

    function enter(permissions: string[] | null): void {
      setConsoleSession({
        enabled: true,
        permissions,
        cache: new ConsoleReadCache({
          person: 'reader',
          effectivePerson: 'reader',
          account: 'account',
          scope: 'test',
          accessRevision: permissions?.join(',') ?? '*',
        }),
      });
    }

    async function mount(): Promise<ShadowRoot> {
      await setConsoleFramesAvailable(true);
      await loadNavigation();
      enter(['view_runtime_sessions']);
      const view = await fixture<WorkerResultsView>(
        html`<worker-results-view></worker-results-view>`
      );
      return view.shadowRoot!;
    }

    function action(root: ShadowRoot): string | undefined {
      return root.querySelector('pin-view')?.shadowRoot?.querySelector('button')
        ?.dataset.action;
    }

    it('withdraws a parent pin on reload and distinguishes a late denial from retry', async () => {
      counts = async () => Response.json({ counts: { all: 2 } });
      const root = await mount();
      await waitUntil(() => root.textContent!.includes('No matching'));
      await waitUntil(() => action(root) === 'view.pin');
      let finish!: (response: Response) => void;
      rows = () => new Promise((resolve) => (finish = resolve));
      const select = root.querySelector('select')!;
      select.value = 'clean';
      select.dispatchEvent(new Event('change'));
      await waitUntil(() => root.textContent!.includes('Loading'));
      expect(action(root)).to.equal(undefined);
      finish(Response.json({}, { status: 403 }));
      await waitUntil(() => !!root.querySelector('[role=alert]'));
      expect(root.textContent).to.include('You cannot read these sessions');
      expect(root.textContent).not.to.include('Try again');
      expect(action(root)).to.equal(undefined);
    });

    it('drops the previous reader’s results and pin after permission loss', async () => {
      rows = async () =>
        Response.json({
          items: [{ ...child, parent_session_id: parent }],
          has_more: false,
        });
      counts = async () => Response.json({}, { status: 503 });
      const root = await mount();
      await waitUntil(
        () => action(root) === 'view.pin' && !!root.querySelector('article')
      );
      enter([]);
      const view = root.host as WorkerResultsView;
      view.requestUpdate();
      await view.updateComplete;
      expect(action(root)).to.equal(undefined);
      expect(root.querySelector('article')).to.equal(null);
      expect(root.textContent).to.include('You cannot read these sessions');
    });

    it('requires a visible parent but permits an empty general view after explicit removal', async () => {
      const root = await mount();
      await waitUntil(() => root.textContent!.includes('No matching'));
      expect(action(root)).to.equal(undefined);
      root.querySelector<HTMLButtonElement>('.chip button')!.click();
      await waitUntil(() => action(root) === 'view.pin');
      expect(
        root.querySelector('pin-view')!.pin?.descriptor.filters.options
      ).to.deep.equal({ result: 'failed' });
      sessions = false;
      await loadNavigation();
      await waitUntil(() => !action(root));
    });

    it('retains the allowed row through a separate counts refusal without offering a pin', async () => {
      let finish!: (response: Response) => void;
      counts = () => new Promise((resolve) => (finish = resolve));
      rows = async () =>
        Response.json({
          items: [{ ...child, parent_session_id: parent }],
          has_more: false,
        });
      const root = await mount();
      await waitUntil(() => !!root.querySelector('article'));
      expect(action(root)).to.equal(undefined);
      finish(Response.json({}, { status: 403 }));
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(root.querySelector('article')).to.exist;
      expect(action(root)).to.equal(undefined);
    });

    it('keeps only an existing exact Unpin on transient failure', async () => {
      saved = true;
      rows = counts = async () => Response.json({}, { status: 503 });
      const root = await mount();
      await waitUntil(() => root.textContent!.includes('Try again'));
      await waitUntil(() => action(root) === 'view.unpin');
      const select = root.querySelector('select')!;
      select.value = 'clean';
      select.dispatchEvent(new Event('change'));
      await waitUntil(() => root.textContent!.includes('Try again'));
      expect(action(root)).to.equal(undefined);
    });
  });

  it('selects only the requested unregistered child, never a sibling or another parent', async () => {
    // One worker by spawn id: the server never returns a sibling, and the
    // view still checks the parent before showing it.
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json(child));
    const view = await fixture<WorkerResultsView>(
      html`<worker-results-view
        sessionId="parent"
        spawnId="run"
      ></worker-results-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => !!root.querySelector('article'));
    expect(String(fetch.firstCall.args[0])).to.equal(
      '/api/v1/runtime-sessions/workers/spawns/run'
    );
    expect(root.textContent).to.include('Which branch?');
    view.sessionId = 'another';
    await waitUntil(() => root.textContent!.includes('not found'));
    expect(root.querySelector('article')).to.equal(null);
  });

  it('expands a multiline summary without hiding the outcome link', async () => {
    sinon.stub(window, 'fetch').callsFake(async () =>
      Response.json({
        items: [
          {
            ...child,
            outcome: {
              ...child.outcome,
              summary: 'A line of evidence.\n'.repeat(12),
            },
          },
        ],
      })
    );
    const view = await fixture<WorkerResultsView>(
      html`<worker-results-view></worker-results-view>`
    );
    const root = view.shadowRoot!;
    const summary = () => root.querySelector('worker-summary')?.shadowRoot;
    await waitUntil(() => !!summary()?.querySelector('button'));
    const button = summary()!.querySelector('button')!;
    const p = summary()!.querySelector('p')!;
    expect(p.clientHeight).to.be.lessThan(p.scrollHeight);
    expect(root.querySelector('footer a')).to.exist;
    button.click();
    await waitUntil(() => button.getAttribute('aria-expanded') === 'true');
    expect(p.clientHeight).to.equal(p.scrollHeight);
    button.click();
    await waitUntil(() => button.getAttribute('aria-expanded') === 'false');
  });

  it('opens the session of a registered worker from an alert link', async () => {
    const registered = {
      ...child,
      id: 'worker-session',
      supervision_state: 'needs_owner',
      inbox_item_id: 'worker:run',
    };
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json(registered));
    const view = await fixture<WorkerResultsView>(
      html`<worker-results-view
        sessionId="worker-session"
        spawnId="run"
      ></worker-results-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => !!root.querySelector('article'));
    expect(root.textContent).to.include('Which branch?');
    expect(
      root.querySelector('a[data-parent]')!.getAttribute('href')
    ).to.include('/parent');
    // Classic has no unified Inbox to open.
    expect(root.querySelector('a[data-inbox]')).to.equal(null);
  });

  it('links a waiting result to its Inbox item in the new console', async () => {
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        person: 'operator',
        effectivePerson: 'operator',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    });
    const row = (id: string, extra: object) => ({
      ...child,
      id,
      spawn_id: id,
      ...extra,
    });
    sinon.stub(window, 'fetch').callsFake(async (input) =>
      String(input).includes('/counts')
        ? Response.json({ counts: { all: 3 } })
        : Response.json({
            items: [
              row('a', {
                supervision_state: 'needs_owner',
                inbox_item_id: 'worker:a',
              }),
              row('b', {
                supervision_state: 'failed',
                inbox_item_id: 'worker:b',
              }),
              row('c', { supervision_state: 'failed' }),
            ],
            has_more: false,
          })
    );
    try {
      const view = await fixture<WorkerResultsView>(
        html`<worker-results-view></worker-results-view>`
      );
      const root = view.shadowRoot!;
      await waitUntil(() => root.querySelectorAll('article').length === 3);
      const links = [...root.querySelectorAll('a[data-inbox]')];
      expect(links.map((a) => a.textContent)).to.deep.equal([
        'Answer in Inbox',
        'Open in Inbox',
      ]);
      expect(links[0].getAttribute('href')).to.equal(
        '/console/inbox?kind=questions&q=worker%3Aa&item=worker%3Aa'
      );
    } finally {
      setConsoleSession(null);
    }
  });

  it('does not treat a zero exit as clean for a registered worker', async () => {
    sinon.stub(window, 'fetch').resolves(
      Response.json([
        {
          ...child,
          id: 'session',
          outcome: null,
          exit_code: 0,
          supervision_state: 'ended_without_outcome',
        },
      ])
    );
    const view = await fixture<WorkerResultsView>(
      html`<worker-results-view sessionId="session"></worker-results-view>`
    );
    await waitUntil(() => !!view.shadowRoot!.querySelector('article'));
    expect(view.shadowRoot!.textContent).to.include('Ended without outcome');
    expect(view.shadowRoot!.textContent).not.to.include('Clean');
  });
});
