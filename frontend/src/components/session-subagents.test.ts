import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import type { SessionRow } from '../session-reader-api';
import { subagentSummary } from './session-subagents';
import type { SessionSubagents } from './session-subagents';
import './session-table';
import { sessionFacts } from './session-facts';
import type { SessionTable } from './session-table';

const row = (
  id: string,
  title: string,
  overrides: Partial<SessionRow> = {}
): SessionRow =>
  ({
    id,
    runtime_session_id: id,
    title,
    display_title: title,
    state: 'live',
    started_at: '2026-01-01T10:00:00Z',
    last_activity_at: '2026-01-01T10:00:00Z',
    duration_seconds: 60,
    turn_count: 1,
    request_count: 0,
    control: { turn_state: 'working' },
    ...overrides,
  }) as SessionRow;

describe('session-subagents', () => {
  let bodies: Array<Record<string, unknown>>;
  let children: Record<string, SessionRow[]>;
  let failing: boolean;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    bodies = [];
    failing = false;
    children = {
      root: [
        row('a', 'Check the changelog', {
          is_subagent: true,
          parent: { id: 'root', title: 'Plan the release' },
          subagents: { total: 1, running: 0, finished: 1 },
        }),
        row('b', 'Run the tests', { is_subagent: true, state: 'ended' }),
      ],
      a: [
        row('c', 'Open each link', {
          is_subagent: true,
          control: { turn_state: 'your_turn' } as SessionRow['control'],
        }),
      ],
    };
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
    sinon.stub(window, 'fetch').callsFake(async (_input, init) => {
      const body = JSON.parse(String(init?.body));
      bodies.push(body);
      if (failing) return new Response('{}', { status: 500 });
      const items = children[body.parent_id] ?? [];
      return new Response(
        JSON.stringify({ items, total: items.length, next_cursor: null })
      );
    });
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.clear();
  });

  const text = (el: Element) =>
    el.shadowRoot!.textContent!.replace(/\s+/g, ' ').trim();
  const mount = () =>
    fixture<SessionSubagents>(
      html`<session-subagents
        .parentId=${'root'}
        .counts=${{ total: 3, running: 1, finished: 2 }}
      ></session-subagents>`
    );

  it('says how many run and finished, and reads nothing until opened', async () => {
    const el = await mount();
    expect(text(el)).to.equal('Show 3 subagents · 1 running, 2 finished');
    // The numbers add up: one that neither runs nor finished is idle.
    expect(subagentSummary({ total: 3, running: 0, finished: 2 })).to.equal(
      '3 subagents · 0 running, 2 finished, 1 idle'
    );
    expect(bodies).to.have.length(0);
  });

  it('opens each depth in place, by task', async () => {
    const el = await mount();
    const toggle = el.shadowRoot!.querySelector('button')!;
    toggle.click();
    await waitUntil(() => text(el).includes('Check the changelog'));
    expect(toggle.getAttribute('aria-expanded')).to.equal('true');
    expect(text(el)).to.contain('Run the tests Finished');
    // Three in all, two of them direct: the difference is named.
    expect(text(el)).to.contain(
      '2 started by this session, 1 by its subagents.'
    );
    expect(
      el.shadowRoot!.querySelector('.row a')!.getAttribute('href')
    ).to.contain('/console/sessions/a');

    const nested =
      el.shadowRoot!.querySelector<SessionSubagents>('session-subagents')!;
    nested.shadowRoot!.querySelector('button')!.click();
    await waitUntil(() => text(nested).includes('Open each link'));
    expect(text(nested)).to.contain('Finished');
    expect(bodies.map((body) => body.parent_id)).to.deep.equal(['root', 'a']);
  });

  it('reads again when the counts move, and not on an equal refresh', async () => {
    const el = await mount();
    el.shadowRoot!.querySelector('button')!.click();
    await waitUntil(() => text(el).includes('Run the tests'));
    el.counts = { total: 3, running: 1, finished: 2 };
    await el.updateComplete;
    expect(bodies).to.have.length(1);
    children.root.push(row('d', 'Write the notes', { is_subagent: true }));
    el.counts = { total: 4, running: 2, finished: 2 };
    await waitUntil(() => text(el).includes('Write the notes'));
    expect(bodies).to.have.length(2);
  });

  it('offers a retry when the list cannot be read', async () => {
    failing = true;
    const el = await mount();
    el.shadowRoot!.querySelector('button')!.click();
    await waitUntil(() => text(el).includes('Could not load the subagents.'));
    failing = false;
    [...el.shadowRoot!.querySelectorAll('button')].at(-1)!.click();
    await waitUntil(() => text(el).includes('Check the changelog'));
  });

  it('shows the holder and machine, keeping ownership in details', async () => {
    const current = row('a', 'Review', {
      source: 'codex',
      owner_name: 'You',
      controller_name: 'Jane Doe',
      machine: 'workstation',
    });
    const child = row('b', 'Inspect', {
      ...current,
      id: 'b',
      same_controller_as_parent: true,
      machine: 'worker',
    });
    const table = await fixture<SessionTable>(
      html`<session-table .rows=${[current, child]}></session-table>`
    );
    await waitUntil(
      () => table.shadowRoot!.querySelectorAll('tr.data').length === 2
    );
    const [first, second] = table.shadowRoot!.querySelectorAll('.subject');
    expect(first!.textContent).to.include('Jane Doe · workstation');
    expect(second!.textContent).to.include('worker');
    expect(second!.textContent).not.to.include('Jane Doe');
    const details = await fixture(
      html`<div>${sessionFacts(current, undefined, false)}</div>`
    );
    for (const label of ['You', 'Jane Doe', 'workstation'])
      expect(details.textContent).to.include(label);
    const old = await fixture(
      html`<div>
        ${sessionFacts({ ...row('c', 'Old', { source: 'codex' }), control: null } as unknown as SessionRow, undefined, false)}
      </div>`
    );
    expect(old.textContent).to.include('Not reported');
    expect(old.textContent).not.to.include('Another member or unassigned');
  });

  it('names the local owner when only the parent has a takeover', async () => {
    const child = row('child', 'Inspect', {
      source: 'codex',
      owner_name: 'You',
      same_owner_as_parent: true,
      same_controller_as_parent: false,
      parent: { id: 'root', title: 'Review' },
    });
    child.control.controller = 'local';
    const details = await fixture(
      html`<div>${sessionFacts(child, undefined, false)}</div>`
    );
    expect(details.textContent).not.to.include('Owner');
    expect(details.textContent).to.include('In control');
    expect(details.textContent).to.include('You');
  });

  it('folds subagents inside the parent row and links a lone one back', async () => {
    const table = await fixture<SessionTable>(
      html`<session-table
        .rows=${[
          row('root', 'Plan the release', {
            subagents: { total: 3, running: 1, finished: 2 },
          }),
          row('x', 'Still busy', {
            is_subagent: true,
            parent: { id: 'quiet', title: 'Quiet parent' },
          }),
          row('y', 'On its own'),
        ]}
      ></session-table>`
    );
    await waitUntil(
      () => table.shadowRoot!.querySelectorAll('tr.data').length === 3
    );
    const [root, lone, plain] =
      table.shadowRoot!.querySelectorAll<HTMLElement>('tr.data');
    expect(!!plain!.querySelector('.lineage')).to.equal(false);
    // Titles and lists keep the same distance from the edges of their row.
    const gap = (line: HTMLElement, name: string, side: 'top' | 'left') =>
      line.querySelector(name)!.getBoundingClientRect()[side] -
      line.getBoundingClientRect()[side];
    expect(gap(root!, '.title', 'top')).to.be.closeTo(
      gap(plain!, '.title', 'top'),
      1
    );
    expect(gap(root!, 'session-subagents', 'left')).to.equal(
      gap(plain!, '.title', 'left')
    );
    const link = lone!.querySelector('[data-testid="session-parent"]')!;
    expect(link.textContent).to.equal('Quiet parent');
    expect(link.getAttribute('href')).to.contain('/console/sessions/quiet');
    const fold = root!.querySelector<SessionSubagents>('session-subagents')!;
    fold.shadowRoot!.querySelector('button')!.click();
    await waitUntil(() => text(fold).includes('Run the tests'));
    // The state lives in the table, so it survives the row's removal.
    await table.updateComplete;
    expect(fold.open).to.equal(true);
  });
});
