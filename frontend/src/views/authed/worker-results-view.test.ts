import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { runtimeSessionPathRedirect } from '../../utils/runtime-session-route';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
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
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async (input) =>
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
