import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  currentConsoleSession,
  setConsoleSession,
} from '../../console-session';
import './flow-proposals-view';
import './settings/flows-settings-view';

const all = ['view_flows', 'execute_flows', 'edit_flows'];
const summary = {
  digest: 'a'.repeat(64),
  flow_id: 'flow',
  flow_name: 'Report',
  reason: 'Reduce time',
  status: 'pending',
  created_at: '2026-01-02T00:00:00Z',
};
const detail = {
  ...summary,
  can_apply: true,
  current_revision: 3,
  source_revision: 2,
  document: {
    flow_id: 'flow',
    proposer_flow_id: 'source',
    diff: [{ field: 'timeout_seconds', before: 900, after: 600 }],
    base_revision: 3,
    evidence: {
      start: '2026-01-01',
      end: '2026-01-02',
      runs: 1,
      execution_ids: ['run'],
    },
    evaluation_window_days: 7,
    expected_outcome: 'Finish earlier',
  },
};
const policy = {
  revision: 1,
  enabled: true,
  rules: [
    {
      id: 'checks',
      type: 'default_branch_ci',
      state: 'failing',
      required_only: true,
    },
  ],
  escalate_after_hours: 3,
};
const flow = { flow_id: 'flow', flow_name: 'Report' };
const json = (value: unknown, status = 200) => Response.json(value, { status });
function element<T extends HTMLElement = HTMLButtonElement>(
  root: ShadowRoot,
  selector: string
): T {
  const result = root.querySelector<T>(selector);
  if (!result) throw new Error(selector);
  return result;
}
function enter(
  root: ShadowRoot,
  selector: string,
  value: string,
  event = 'input'
): void {
  const field = element<HTMLInputElement>(root, selector);
  field.value = value;
  field.dispatchEvent(new Event(event, { bubbles: true }));
}
const rows = (root: ShadowRoot) =>
  element(root, 'flow-decision-list').shadowRoot!;
const waiting = (root: ShadowRoot, selector: string) =>
  waitUntil(() => !!root.querySelector(selector));
function serve(
  read: (path: string, init: RequestInit) => Response | undefined = () =>
    undefined
) {
  return sinon.stub(window, 'fetch').callsFake(async (input, init) => {
    const path = new URL(String(input), location.origin).pathname.replace(
      '/api/v1',
      ''
    );
    const custom = read(path, init ?? {});
    if (custom) return custom;
    if (path.endsWith('/count'))
      return json({
        total: 120,
        matched: 70,
        held: 1,
        pending: 4,
        targets: 6,
        matched_targets: 3,
      });
    if (path.endsWith('/targets'))
      return json({
        items: [{ ...flow, id: 'flow', matched: 2, pending: 1 }],
        next_after: null,
      });
    if (path.endsWith('/summaries'))
      return json({ items: [summary], next_after: null });
    if (path.endsWith(summary.digest)) return json(detail);
    if (path.endsWith('/flow-governor')) return json(policy);
    if (path.endsWith('/flows'))
      return json({ flows: [flow], next_after: null });
    if (path.endsWith('/evaluate'))
      return json({
        flows: [
          { ...flow, action: 'error', error_message: 'Tracker unavailable' },
        ],
        next_after: null,
      });
    return json({});
  });
}
async function mount(queue: boolean, permissions = all): Promise<ShadowRoot> {
  const cache = new ConsoleReadCache({
    person: 'viewer',
    effectivePerson: 'viewer',
    account: 'account',
    scope: 'work',
    accessRevision: '1',
  });
  setConsoleSession({ enabled: true, permissions, cache });
  const page = await fixture(
    queue
      ? html`<flow-proposals-view></flow-proposals-view>`
      : html`<flows-settings-view></flows-settings-view>`
  );
  const host = queue ? 'proposal-queue' : 'governor-settings';
  await waiting(page.shadowRoot!, host);
  return element(page.shadowRoot!, host).shadowRoot!;
}

describe('flow settings and proposals in the new frame', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'example-session'));
  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    localStorage.removeItem('accessToken');
  });
  for (const queue of [true, false]) {
    const title = queue ? 'Proposals' : 'Flow settings';
    it(
      title + ' denies without reading and clears content on a scope change',
      async () => {
        const fetch = serve();
        const denied = await mount(queue, []);
        await waiting(denied, '[role=alert]');
        expect(fetch.called).to.equal(false);
        const root = await mount(queue);
        await waitUntil(() =>
          root
            .querySelector('flow-decision-list')
            ?.shadowRoot?.textContent?.includes('Report')
        );
        expect(root.querySelectorAll('.primary')).to.have.length(1);
        setConsoleSession(null);
        await waiting(root, '[role=alert]');
        expect(
          root.querySelector('flow-decision-list,textarea,[data-field]')
        ).to.equal(null);
      }
    );
    it(
      title + ' retries only the failed read and shows an empty state',
      async () => {
        let down = true;
        const fetch = serve((path) => {
          if (path.endsWith(queue ? '/summaries' : '/flow-governor'))
            return down
              ? json({}, 503)
              : json(
                  queue
                    ? { items: [], next_after: null }
                    : { ...policy, enabled: false, rules: [] }
                );
          if (path.endsWith('/count'))
            return json({ total: 0, matched: 0, pending: 0, held: 0 });
          if (path.endsWith('/flows'))
            return json({ flows: [], next_after: null });
        });
        const root = await mount(queue);
        await waiting(root, '[role=alert] button');
        down = false;
        element(root, '[role=alert] button').click();
        await waitUntil(() =>
          root.textContent?.includes(
            queue ? 'Suggested flow changes' : 'Hold participating flows'
          )
        );
        expect(
          fetch.getCalls().filter((c) => String(c.args[0]).includes('/count?'))
        ).to.have.length(1);
      }
    );
  }
  it('restores a cached search on Back before refreshing its page', async () => {
    let offline = false;
    serve((path) =>
      offline && path.endsWith('/summaries') ? json({}, 503) : undefined
    );
    const root = await mount(true);
    await waiting(root, 'input[type=search]');
    enter(root, 'input[type=search]', 'runtime');
    await waitUntil(() =>
      root
        .querySelector('flow-decision-list')
        ?.shadowRoot?.querySelector('.entry')
    );
    const session = currentConsoleSession()!;
    root.host.remove();
    offline = true;
    const queue = await fixture(
      html`<proposal-queue .session=${session}></proposal-queue>`
    );
    const restored = queue.shadowRoot!;
    await waiting(restored, '[role=alert]');
    expect(
      element<HTMLInputElement>(restored, 'input[type=search]').value
    ).to.equal('runtime');
    expect(rows(restored).textContent).to.contain('Report');
    expect(restored.textContent).to.contain('Showing data from');
    expect(JSON.stringify(history.state)).not.to.contain('runtime');
  });

  it('shows the rule slots and the proposal window before reads finish', async () => {
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Promise<Response>(() => {}));
    const settings = await mount(false);
    await waiting(settings, '[data-skeleton-row]');
    expect(settings.querySelector('sl-spinner')).to.equal(null);
    const queue = await mount(true);
    await waitUntil(() =>
      queue
        .querySelector('flow-decision-list')
        ?.shadowRoot?.querySelector('[data-skeleton-row]')
    );
    const header = element(queue, 'console-route-skeleton').shadowRoot!;
    expect(header.querySelector('[data-skeleton-count] .stroke')).to.exist;
    expect(queue.querySelector('sl-spinner')).to.equal(null);
  });

  it('never leaves checked draft results alongside a newer revision', async () => {
    let revision = 1;
    serve((path, init) => {
      if (path.endsWith('/flow-governor')) {
        if (init.method === 'PUT') {
          revision = 2;
          return json({}, 412);
        }
        return json({ ...policy, revision });
      }
    });
    const root = await mount(false);
    await waiting(root, '[data-check]');
    enter(root, '[data-field=id]', 'changed');
    element(root, '[data-check]').click();
    await waitUntil(() => root.textContent?.includes('Draft checked'));
    element(root, '[data-save]').click();
    await waitUntil(() => root.textContent?.includes('Keep my draft'));
    expect(root.textContent).not.to.contain('Check results');
    expect(root.textContent).to.contain('Participating flows');
    expect(element<HTMLInputElement>(root, '[data-field=id]').value).to.equal(
      'changed'
    );
  });

  it('shows independent counts and checks without enabling edits', async () => {
    const fetch = serve();
    const root = await mount(false, ['view_flows', 'execute_flows']);
    await waiting(root, '[data-check]');
    expect(root.querySelector('[data-save],[data-add]')).to.equal(null);
    expect(element<HTMLFieldSetElement>(root, 'fieldset').disabled).to.equal(
      true
    );
    expect(root.textContent).to.contain('70 of 120');
    expect(
      fetch.getCalls().some((c) => String(c.args[0]).includes('/evaluate'))
    ).to.equal(false);
    element(root, '[data-check]').click();
    await waitUntil(() => rows(root).textContent?.includes('Cannot tell yet'));
    expect(rows(root).textContent).not.to.contain('Would pass');
  });
  it('keeps an edit-only draft after a conditional conflict and requires another review', async () => {
    let stored = policy;
    const fetch = serve((path, init) => {
      if (path.endsWith('flow-governor')) {
        if (init.method === 'PUT') {
          stored = { ...policy, revision: 2 };
          return json({ detail: { current_revision: 2 } }, 412);
        }
        return json(stored);
      }
    });
    const root = await mount(false, ['view_flows', 'edit_flows']);
    await waiting(root, '[data-field=id]');
    expect(root.querySelector('[data-check]')).to.equal(null);
    enter(root, '[data-field=id]', 'changed');
    await waitUntil(() => !element(root, '[data-save]').disabled);
    element(root, '[data-save]').click();
    await waitUntil(() => root.textContent?.includes('again to confirm'));
    await waitUntil(() => rows(root).textContent?.includes('Report'));
    element(root, '[data-save]').click();
    await waitUntil(() => root.textContent?.includes('Keep my draft'));
    expect(element<HTMLInputElement>(root, '[data-field=id]').value).to.equal(
      'changed'
    );
    expect(element(root, '[data-save]').disabled).to.equal(true);
    const saves = fetch.getCalls().filter((c) => c.args[1]?.method === 'PUT');
    expect(saves).to.have.length(1);
    expect(new Headers(saves[0].args[1]?.headers).get('If-Match')).to.equal(
      '"1"'
    );
    element(root, '[role=alert] .actions button').click();
    await waitUntil(() => !element(root, '[data-save]').disabled);
    expect(root.textContent).to.contain('Revision 2');
  });
  it('invalidates a removed rule, checks nullable thresholds and reads back a save', async () => {
    let stored: unknown = policy;
    const fetch = serve((path, init) => {
      if (path.endsWith('flow-governor')) {
        if (init.method === 'PUT')
          stored = { ...JSON.parse(String(init.body)), revision: 2 };
        return json(stored);
      }
    });
    const root = await mount(false);
    await waiting(root, '[data-check]');
    element(root, '[data-check]').click();
    await waitUntil(() => root.textContent?.includes('Draft checked'));
    element(root, '.rule button').click();
    await waitUntil(
      () => root.activeElement === root.querySelector('[data-add]')
    );
    expect(root.textContent).not.to.contain('Draft checked');
    element(root, '[data-add]').click();
    await waiting(root, '[data-field=id]');
    enter(root, '[data-field=id]', 'queue');
    await new Promise(requestAnimationFrame);
    enter(root, '[data-field=type]', 'ci_queue', 'change');
    await waiting(root, '[data-field=max_queued]');
    element(root, '[data-check]').click();
    await waiting(root, '[role=alert]');
    enter(root, '[data-field=max_queued]', '6');
    await new Promise(requestAnimationFrame);
    enter(root, '[data-field=escalate_after_hours]', '');
    element(root, '[data-check]').click();
    await waitUntil(() => root.textContent?.includes('Draft checked'));
    element(root, '[data-save]').click();
    await waitUntil(() => root.textContent?.includes('Saved.'));
    expect(stored).to.deep.include({ revision: 2, escalate_after_hours: null });
    expect(
      fetch.getCalls().filter((c) => c.args[1]?.method === 'PUT')
    ).to.have.length(1);
  });
  it('searches and groups within a single scope and pages in blocks of fifty', async () => {
    const fetch = serve();
    const root = await mount(true);
    await waiting(root, 'input[type=search]');
    enter(root, 'input[type=search]', 'runtime');
    await waitUntil(() =>
      fetch.getCalls().some((c) => String(c.args[0]).includes('q=runtime'))
    );
    element(root, 'button[aria-pressed]').click();
    await waitUntil(() =>
      root
        .querySelector('flow-decision-list')
        ?.shadowRoot?.textContent?.includes('2 proposals')
    );
    const url = fetch
      .getCalls()
      .map((c) => String(c.args[0]))
      .find((s) => s.includes('/targets?'))!;
    expect(url).to.include('q=runtime');
    expect(url).to.include('limit=50');
    element(rows(root), '.entry').click();
    await waitUntil(() =>
      fetch.getCalls().some((c) => String(c.args[0]).includes('flow_id=flow'))
    );
  });
  it('keeps evidence readable without granting a vote', async () => {
    serve();
    const root = await mount(true, ['view_flows']);
    await waitUntil(
      () =>
        !root.querySelector<HTMLButtonElement>('.primary')?.disabled &&
        !!root.querySelector('.primary')
    );
    element(root, '.primary').click();
    await waitUntil(() =>
      rows(root).textContent?.includes('Only an authorized')
    );
    expect(rows(root).querySelector('textarea,[value=accept]')).to.equal(null);
    expect(rows(root).querySelector('a[href="/console/runs/run"]')).to.exist;
  });
  it('blocks stale evidence and keeps rejection available', async () => {
    serve((path) =>
      path.endsWith(summary.digest)
        ? json({ ...detail, can_apply: false })
        : undefined
    );
    const root = await mount(true);
    await waitUntil(() =>
      root
        .querySelector('flow-decision-list')
        ?.shadowRoot?.querySelector('.entry')
    );
    element(rows(root), '.entry').click();
    await waiting(rows(root), 'textarea');
    expect(element(rows(root), '[value=accept]').disabled).to.equal(true);
    expect(element(rows(root), '[value=reject]').disabled).to.equal(false);
  });
  for (const lost of [true, false]) {
    it(
      lost
        ? 'confirms a lost response by digest'
        : 'preserves the losing note alongside the winning receipt',
      async () => {
        let voted = false;
        const fetch = serve((path, init) => {
          if (path.endsWith('/decision')) {
            expect(JSON.parse(String(init.body))).to.deep.equal({
              note: 'Trial.',
              decision: 'accept',
            });
            voted = true;
            if (lost) throw new TypeError('Disconnected');
            return json({}, 409);
          }
          if (voted && path.endsWith(summary.digest))
            return json({
              ...detail,
              status: lost ? 'applied' : 'rejected',
              applied_revision: lost ? 4 : null,
              note: lost ? 'Trial.' : 'Keep it.',
            });
        });
        const root = await mount(true);
        await waitUntil(() =>
          root
            .querySelector('flow-decision-list')
            ?.shadowRoot?.querySelector('.entry')
        );
        element(rows(root), '.entry').click();
        await waiting(rows(root), 'textarea');
        element(rows(root), '[value=accept]').click();
        await waiting(rows(root), '[role=alert]');
        expect(rows(root).activeElement?.tagName).to.equal('TEXTAREA');
        enter(rows(root), 'textarea', 'Trial.');
        element(rows(root), '[value=accept]').click();
        element(rows(root), '[value=accept]').click();
        await waiting(root, '.receipt');
        expect(root.activeElement).to.equal(root.querySelector('.receipt'));
        expect(root.textContent).to.contain(lost ? 'Revision 4' : 'Keep it.');
        if (!lost)
          expect(
            element<HTMLTextAreaElement>(root, '.receipt textarea').value
          ).to.equal('Trial.');
        expect(
          fetch.getCalls().filter((c) => c.args[1]?.method === 'POST')
        ).to.have.length(1);
      }
    );
  }

  it('titles the browser tab after each page', async () => {
    serve();
    await mount(true);
    expect(document.title.startsWith('Proposals')).to.equal(true);
    setConsoleSession(null);
    await mount(false);
    expect(document.title.startsWith('Flow settings')).to.equal(true);
  });

  const statuses = (root: ShadowRoot) =>
    [
      ...root.querySelectorAll<HTMLOptionElement>(
        'select[aria-label=Status] option'
      ),
    ].map((option) => option.value);
  const counts = (total: number, matched: number, pending = 0) =>
    json({
      total,
      matched,
      held: 0,
      pending,
      targets: total ? 2 : 0,
      matched_targets: matched ? 1 : 0,
    });
  const decided = { ...summary, status: 'applied' };

  it('keeps every status and the history reachable when nothing waits', async () => {
    const fetch = serve((path) => {
      const query = new URL(String(fetch.lastCall.args[0]), location.origin)
        .searchParams;
      const waitingOnly = query.get('status') === 'pending';
      if (path.endsWith('/count'))
        return waitingOnly ? counts(3, 0) : counts(3, 3);
      if (path.endsWith('/summaries'))
        return json({ items: waitingOnly ? [] : [decided], next_after: null });
      return undefined;
    });
    const root = await mount(true);
    await waiting(root, '.empty');
    // The filters stay on the page; the old status filter's five choices.
    expect(statuses(root)).to.deep.equal([
      'pending',
      'applied',
      'rejected',
      'stale',
      '',
    ]);
    expect(element(root, '.empty').textContent).to.contain(
      'Nothing is waiting for a decision.'
    );
    [...root.querySelectorAll<HTMLButtonElement>('.empty button')]
      .find((b) => b.textContent!.includes('Show decided proposals'))!
      .click();
    await waitUntil(() =>
      root
        .querySelector('flow-decision-list')
        ?.shadowRoot?.textContent?.includes('Reduce time')
    );
    const url = fetch
      .getCalls()
      .map((c) => String(c.args[0]))
      .filter((s) => s.includes('/summaries?'))
      .pop()!;
    expect(new URL(url, location.origin).searchParams.has('status')).to.equal(
      false
    );
  });

  it('keeps the filters when a status or an empty account returns nothing', async () => {
    let total = 3;
    const fetch = serve((path) => {
      if (path.endsWith('/count')) return counts(total, 0);
      if (path.endsWith('/summaries'))
        return json({ items: [], next_after: null });
      return undefined;
    });
    const root = await mount(true);
    await waiting(root, '.empty');
    const status = element<HTMLSelectElement>(
      root,
      'select[aria-label=Status]'
    );
    status.value = 'rejected';
    status.dispatchEvent(new Event('change'));
    await waitUntil(() =>
      root.querySelector('.empty')?.textContent?.includes('No matching')
    );
    expect(statuses(root)).to.have.length(5);
    element(root, '.empty button').click();
    await waitUntil(() =>
      fetch
        .getCalls()
        .some(
          (c) =>
            String(c.args[0]).includes('/summaries?') &&
            !String(c.args[0]).includes('status=')
        )
    );
    // No proposal at all: the explanation, and still every filter.
    total = 0;
    setConsoleSession(null);
    const empty = await mount(true);
    await waitUntil(() =>
      empty.querySelector('.empty')?.textContent?.includes('Suggested flow')
    );
    expect(statuses(empty)).to.have.length(5);
    expect(empty.querySelector('input[type=search]')).to.exist;
  });
});
