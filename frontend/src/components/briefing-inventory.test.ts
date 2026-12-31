import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { render } from 'lit';
import sinon from 'sinon';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import { invalidateApiCaches } from '../api';
import type {
  BriefingSection,
  InventoryDetails,
} from '../console-briefing-api';
import {
  chooseTab,
  COLUMNS,
  rowHref,
  viewAllHref,
  type BriefingInventory,
} from './briefing-inventory';
import './briefing-inventory';

const at = '2026-12-16T00:00:00Z';
const env = (details: InventoryDetails, items: unknown[] = []) =>
  ({
    section: 'inventory',
    scope: 's'.repeat(64),
    range: '30d',
    since: at,
    until: at,
    prior_since: at,
    prior_until: at,
    as_of: at,
    buckets: [],
    visible: true,
    unit: 'objects',
    headline: 2,
    prior: null,
    coverage: {},
    details,
    items,
    next_cursor: null,
  }) as BriefingSection<InventoryDetails>;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('Home Inventory body', () => {
  it('names the scopes of the managed agent, non-retired flow and discovery device counts', async () => {
    const el = await fixture<BriefingInventory>(
      html`<briefing-inventory
        .data=${env({ counts: { agents: 2, flows: 3, models: 5, tools: 6, devices: 4 }, first: 'agents' })}
      ></briefing-inventory>`
    );
    const root = el.shadowRoot!;
    for (const [tab, label] of [
      ['agents', 'Managed agents'],
      ['flows', 'Flows'],
      ['models', 'Models'],
      ['tools', 'Tools'],
      ['devices', 'Devices'],
    ]) {
      expect(root.querySelector(`[data-tab="${tab}"]`)?.textContent).to.contain(
        label
      );
    }
    // Where another page counts a wider set, the panel says what is included.
    expect(root.querySelector('[data-includes]')?.textContent).to.contain(
      'Discovered agents and all-time usage are on the Agents page.'
    );
  });

  it('counts all known machines, and says how many reported and since when', async () => {
    const el = await fixture<BriefingInventory>(
      html`<briefing-inventory
        .selection=${{ tab: 'devices', sort: 'last-seen', direction: 'desc' }}
        .data=${env({ counts: { devices: 41 }, first: 'devices', sorts: { devices: ['last-seen'] }, reported: { machines: 9, days: 7 } })}
      ></briefing-inventory>`
    );
    expect(
      el.shadowRoot!.querySelector('[data-includes]')?.textContent
    ).to.equal('All known machines. 9 of 41 reported in the last 7 days.');
    const seen = COLUMNS.devices.find((c) => c.label === 'Last seen')!;
    expect(seen.value({ id: 'm', name: 'Machine', last_seen: null })).to.equal(
      'No report'
    );
  });

  it('keeps a pinned empty tab and refuses an unavailable sort instead of opening a populated tab', async () => {
    const el = await fixture<BriefingInventory>(
      html`<briefing-inventory
        .selection=${{ tab: 'flows', sort: 'runs', direction: 'desc' }}
        .data=${env({ counts: { agents: 20, flows: 0 }, sorts: { agents: ['name'], flows: ['runs', 'name'] } })}
      ></briefing-inventory>`
    );
    expect(
      el
        .shadowRoot!.querySelector('[aria-selected=true]')
        ?.getAttribute('data-tab')
    ).to.equal('flows');
    el.data = env({
      counts: { agents: 20, flows: 10 },
      sorts: { agents: ['name'], flows: ['name'] },
    });
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.contain('no longer available');
    expect(fetch.called).to.be.false;
  });
  let fetch: sinon.SinonStub;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    fetch = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      const tab = url.searchParams.get('tab')!;
      return json({
        ...env(
          {
            tab: tab as never,
            sort: url.searchParams.get('sort') ?? 'name',
            direction: 'desc',
            range: '30d',
          },
          [
            {
              id: tab + '-1',
              name:
                tab === 'agents'
                  ? 'An example agent with a very long display name that has to wrap'
                  : 'Example ' + tab,
              requests: 1200,
              runs: tab === 'flows' ? 3 : undefined,
              spend: null,
              unpriced: 3,
            },
          ]
        ),
        range: url.searchParams.get('range'),
      });
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('keeps restored counts but waits for the panel before reading the latest rows', async () => {
    const data = env({ counts: { agents: 10 }, sorts: { agents: ['name'] } });
    const el = await fixture<BriefingInventory>(
      html`<briefing-inventory
        style="position:fixed;top:300vh;left:0;width:500px;display:block"
        defer-rows
        .data=${data}
      ></briefing-inventory>`
    );
    expect(el.shadowRoot!.querySelector('[data-tab=agents]')).to.exist;
    expect(
      el.shadowRoot!.querySelector('.loading-label')?.textContent
    ).to.contain('Loading agents');
    expect(el.shadowRoot!.querySelectorAll('.placeholder')).to.have.length(
      window.innerWidth < 768 ? 3 : 6
    );
    el.range = '7d';
    await el.updateComplete;
    expect(fetch.called).to.be.false;
    el.style.top = '0';
    await waitUntil(() => fetch.called);
    expect(fetch.calledOnce).to.be.true;
    expect(String(fetch.firstCall.args[0])).to.include('range=7d');
  });

  for (const pinned of [false, true]) {
    it(`loads an offscreen ${pinned ? 'pinned' : 'explicitly opened'} list immediately`, async () => {
      await fixture<BriefingInventory>(
        html`<briefing-inventory
          style="position:fixed;top:300vh;width:500px"
          ?defer-rows=${pinned}
          .selection=${pinned ? { tab: 'agents', sort: 'name', direction: 'asc' } : undefined}
          .data=${env({ counts: { agents: 10 }, sorts: { agents: ['name'] } })}
        ></briefing-inventory>`
      );
      expect(fetch.calledOnce).to.be.true;
    });
  }

  it('shares an unfinished read when refreshed parent data arrives', async () => {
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
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    fetch.callsFake(async () => {
      await held;
      return json({}, 503);
    });
    try {
      const el = await fixture<BriefingInventory>(
        html`<briefing-inventory
          .data=${env({ counts: { agents: 2 }, sorts: { agents: ['requests'] } })}
        ></briefing-inventory>`
      );
      await waitUntil(() => fetch.called);
      const signal = fetch.firstCall.args[1].signal as AbortSignal;
      el.data = { ...el.data! };
      await el.updateComplete;
      expect(signal.aborted).to.equal(false);
      expect(fetch.callCount).to.equal(1);
      el.remove();
      expect(signal.aborted).to.equal(true);
    } finally {
      release();
      setConsoleSession(null);
    }
  });

  it('keeps the six priority orders', () => {
    expect(Object.keys(COLUMNS)).to.deep.equal([
      'agents',
      'flows',
      'models',
      'tools',
      'people',
      'devices',
    ]);
    expect(COLUMNS.agents.map((c) => c.label)).to.deep.equal([
      'State',
      'Last seen',
      'Model',
      'Requests',
      'Tokens',
      'Est. cost',
    ]);
    expect(COLUMNS.flows.map((c) => c.label)).to.deep.equal([
      'Last run',
      'Runs',
      'Failed',
      'Tokens',
      'Est. cost',
    ]);
    expect(COLUMNS.models.map((c) => c.label)).to.deep.equal([
      'Provider',
      'Requests',
      'Tokens',
      'Est. cost',
    ]);
    expect(COLUMNS.tools.map((c) => c.label)).to.deep.equal([
      'Server',
      'Calls',
      'Failed',
    ]);
    expect(COLUMNS.people.map((c) => c.label)).to.deep.equal([
      'Role',
      'Last login',
      'Agents',
      'Tokens',
      'Est. cost',
    ]);
    expect(COLUMNS.devices.map((c) => c.label)).to.deep.equal([
      'Runner',
      'Last seen',
      'People',
      'Agents',
    ]);
  });

  it('opens a remembered tab only while it is allowed and populated, else the first populated', () => {
    const details: InventoryDetails = {
      counts: { agents: 0, flows: 3, tools: 9 },
      first: 'flows',
    };
    expect(chooseTab(details, 'tools')).to.equal('tools');
    expect(chooseTab(details, 'agents')).to.equal('flows');
    // People is not permitted here: never opened from memory.
    expect(chooseTab(details, 'people')).to.equal('flows');
    expect(
      chooseTab({ counts: { agents: 0 }, first: null }, undefined)
    ).to.equal('agents');
  });

  it('shows only permitted tabs with independent counts and moves by keyboard', async () => {
    const el = await fixture<BriefingInventory>(
      html`<briefing-inventory
        .data=${env({
          counts: { agents: 2, flows: 4, models: null },
          first: 'agents',
          sorts: { agents: ['last-active', 'name'], flows: ['last-run'] },
        })}
      ></briefing-inventory>`
    );
    const root = el.shadowRoot!;
    const tabs = [...root.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
    expect(tabs.map((t) => t.dataset.tab)).to.deep.equal([
      'agents',
      'flows',
      'models',
    ]);
    // A null count is unavailable, never zero.
    expect(tabs[2].textContent).to.contain('·');
    await waitUntil(() => root.querySelector('tbody tr'));
    expect(root.querySelector('table')?.getAttribute('aria-label')).to.equal(
      'Agents'
    );
    expect(root.querySelector('th')?.textContent).to.contain('Agent');
    expect(root.querySelector('tbody td a')!.getAttribute('href')).to.equal(
      '/console/agents/agents-1'
    );
    expect(root.querySelector('tbody')!.textContent).to.contain('Unpriced');
    tabs[0].focus();
    tabs[0].dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })
    );
    await waitUntil(
      () =>
        root
          .querySelector('[data-tab="flows"]')!
          .getAttribute('aria-selected') === 'true'
    );
    expect(root.activeElement).to.equal(
      root.querySelector('[data-tab="flows"]')
    );
    await waitUntil(() =>
      fetch.args.some(([u]) => String(u).includes('tab=flows'))
    );
  });

  it('keeps the first sort selected when switching between counted tabs', async () => {
    const el = await fixture<BriefingInventory>(
      html`<briefing-inventory
        .data=${env({
          counts: { agents: 120, flows: 500 },
          first: 'agents',
          sorts: {
            agents: ['last-active', 'requests', 'name'],
            flows: ['last-run', 'runs', 'name'],
          },
        })}
      ></briefing-inventory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('tbody'));
    const sort = () =>
      root.querySelector<HTMLSelectElement>('[aria-label=Sort]')!.value;
    expect(sort()).to.equal('last-active');
    root.querySelector<HTMLButtonElement>('[data-tab=flows]')!.click();
    await el.updateComplete;
    expect(sort()).to.equal('last-run');
    root.querySelector<HTMLButtonElement>('[data-tab=agents]')!.click();
    await el.updateComplete;
    expect(sort()).to.equal('last-active');
  });

  it('does not say that a flow without visible runs never ran', async () => {
    const cells = (row: Record<string, unknown>) => {
      const host = document.createElement('div');
      render(
        COLUMNS.flows.map((c) => html`<i>${c.value(row as never)}</i>`),
        host
      );
      return [...host.children].map((cell) => cell.textContent!.trim());
    };
    expect(cells({ id: 'a', name: 'theirs', runs: null })).to.deep.equal(
      Array(5).fill('—')
    );
    expect(cells({ id: 'b', name: 'mine', runs: 0 })[0]).to.equal('No runs');
  });

  it('keeps the same sort and range on View all', async () => {
    expect(viewAllHref('models', 'spend', 'desc', '7d')).to.equal(
      '/console/models?sort=spend&direction=desc&range=7d'
    );
    // The lists have no calendar periods; open the nearest one they do have.
    expect(viewAllHref('models', undefined, undefined, 'this-month')).to.equal(
      '/console/models?range=30d'
    );
    expect(rowHref('tools', { id: 't', name: 'x' })).to.equal(
      '/console/tools#tool=x'
    );
    expect(rowHref('tools', { id: 't', name: 'a&b' })).to.equal(
      '/console/tools#tool=a%26b'
    );
    expect(rowHref('tools', { id: 't', name: null })).to.equal(
      '/console/tools'
    );
    const el = await fixture<BriefingInventory>(
      html`<briefing-inventory
        .range=${'7d'}
        .data=${env({
          counts: { agents: 2 },
          first: 'agents',
          sorts: { agents: ['last-active', 'requests', 'name'] },
        })}
      ></briefing-inventory>`
    );
    const root = el.shadowRoot!;
    const sort = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Sort"]'
    )!;
    sort.value = 'requests';
    sort.dispatchEvent(new Event('change'));
    await waitUntil(() =>
      fetch.args.some(([u]) => String(u).includes('sort=requests'))
    );
    await waitUntil(() =>
      root
        .querySelector('a[href^="/console/agents?"]')
        ?.getAttribute('href')
        ?.includes('sort=requests')
    );
    expect(
      root.querySelector('a[href^="/console/agents?"]')!.getAttribute('href')
    ).to.contain('range=7d');
  });

  it('distinguishes an empty and an unavailable tab without pending reads', async () => {
    const el = await fixture<BriefingInventory>(
      html`<briefing-inventory
        .data=${env({ counts: { agents: 1, flows: 0, models: null }, first: 'agents' })}
      ></briefing-inventory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('tbody'));
    root.querySelector<HTMLButtonElement>('[data-tab=flows]')!.click();
    await el.updateComplete;
    expect(root.textContent).to.contain('No flows yet');
    root.querySelector<HTMLButtonElement>('[data-tab=models]')!.click();
    await el.updateComplete;
    expect(root.textContent).to.contain('Count unavailable');
    expect(root.querySelector('[aria-busy=true]')).not.to.exist;
  });

  it('links the run total to the selected flow and the same range', async () => {
    const el = await fixture<BriefingInventory>(
      html`<briefing-inventory
        .range=${'7d'}
        .data=${env({ counts: { flows: 8 }, first: 'flows' })}
      ></briefing-inventory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('tbody'));
    expect(
      root.querySelector('td[data-label="Runs"] a')?.getAttribute('href')
    ).to.equal('/console/runs?flow_id=flows-1&range=7d');
  });

  it('offers setup and invitation only through the permitted shell catalogue', async () => {
    const wrap = await fixture<HTMLDivElement>(html`<div></div>`);
    const launch = sinon.spy();
    wrap.addEventListener('console-launch', launch);
    wrap.addEventListener('console-lane-add', (event) => {
      (event as CustomEvent).detail.respond([
        { id: 'person.invite', label: 'Invite a person' },
        { id: 'model.create', label: 'Add a model' },
      ]);
    });
    const el = document.createElement('briefing-inventory');
    el.data = env({
      counts: { people: 1, models: 0, flows: 0 },
      first: 'people',
    });
    wrap.append(el);
    await el.updateComplete;
    const root = el.shadowRoot!;
    const action = () => root.querySelector<HTMLButtonElement>('[data-setup]');
    expect(action()?.textContent?.trim()).to.equal('Invite a person');
    action()!.click();
    expect(launch.firstCall.args[0].detail.id).to.equal('person.invite');
    root.querySelector<HTMLButtonElement>('[data-tab=flows]')!.click();
    await el.updateComplete;
    expect(action()).not.to.exist;
    root.querySelector<HTMLButtonElement>('[data-tab=models]')!.click();
    await el.updateComplete;
    expect(action()?.textContent?.trim()).to.equal('Add a model');
  });
});
