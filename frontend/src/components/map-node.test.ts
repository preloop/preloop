import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { MapNodeDetails } from '../console-map-api';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { argumentText, relationWords, type MapNodeDrawer } from './map-node';
import './map-node';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const RULE = 'rule:00000000-0000-4000-8000-000000000001';
const AGENT = 'agent:00000000-0000-4000-8000-000000000002';
const LONG = 'x'.repeat(3000);

function details(extra: Partial<MapNodeDetails> = {}): MapNodeDetails {
  return {
    revision: 'r1',
    node: {
      id: RULE,
      kind: 'rule',
      lane: 'rules',
      name: 'Refunds over 100',
      state: 'Held',
      detail: '1 held request',
      href: '/console/rules?rule=1',
    },
    neighbour_count: 1,
    neighbours: [
      {
        id: AGENT,
        kind: 'agent',
        lane: 'agents',
        name: 'Example agent',
        state: 'Connected',
        detail: 'Example laptop',
      },
    ],
    relations: [
      {
        source: AGENT,
        target: RULE,
        relationship: 'Evaluated by',
        evidence: 'effective',
        sign_in: 'own',
      },
    ],
    next_cursor: null,
    held: [
      {
        id: 'h1',
        asked_by: 'Example agent',
        tool: 'stripe_create_refund',
        server: 'Example payments',
        arguments: { amount: 24000, note: LONG, markup: '<img src=x>' },
        rule: 'Refunds over 100 need a decision',
        compared: '24000 exceeds 10000',
        deadline: null,
        href: '/console/approval/h1',
      },
    ],
    cases: [
      {
        id: 'h1',
        title: 'Example agent asks to refund',
        status: 'pending',
        href: '/console/approval/h1',
      },
    ],
    ...extra,
  };
}

describe('Node details drawer', () => {
  let answer: () => Response;

  const mount = async (): Promise<MapNodeDrawer> => {
    const el = await fixture<MapNodeDrawer>(
      html`<map-node .node=${RULE} scope=${'s'.repeat(64)}></map-node>`
    );
    await waitUntil(
      () => !el.shadowRoot!.querySelector('[aria-busy="true"]'),
      'details read'
    );
    return el;
  };

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    answer = () => json(details());
    sinon.stub(window, 'fetch').callsFake(async () => answer());
  });

  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });

  it('reads all four gate facts in place with full long arguments as text', async () => {
    const el = await mount();
    const facts = el.shadowRoot!.querySelector(
      'dl[aria-label="Held request"]'
    )!;
    const text = facts.textContent!;
    expect(text).to.contain('Asked by');
    expect(text).to.contain('Example agent');
    expect(text).to.contain('stripe_create_refund · Example payments');
    expect(text).to.contain(LONG);
    expect(text).to.contain('Refunds over 100 need a decision');
    // Returned text is never markup.
    expect(facts.querySelector('img')).to.equal(null);
    expect(text).to.contain('<img src=x>');
    expect(facts.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/approval/h1'
    );
  });

  it('has one primary, Open page, and focuses the title', async () => {
    const el = await mount();
    const primaries = el.shadowRoot!.querySelectorAll('.primary');
    expect(primaries.length).to.equal(1);
    expect(primaries[0].textContent).to.equal('Open page');
    expect(el.shadowRoot!.activeElement?.localName).to.equal('h2');
  });

  it('uses the generated label for both the visible and accessible neighbour name', async () => {
    const data = details();
    data.neighbours[0].name = 'Example IDE mcp_config';
    data.neighbours[0].name_is_default = true;
    answer = () => json(data);
    const el = await mount();
    const item = el.shadowRoot!.querySelector('.neighbours button')!;
    expect(item.textContent).to.contain('Example IDE MCP configuration');
    expect(item.getAttribute('aria-label')).to.contain(
      'Example IDE MCP configuration'
    );
  });

  it('labels neighbours with relationship, sign-in and evidence', async () => {
    const el = await mount();
    const item = el.shadowRoot!.querySelector('.neighbours button')!;
    expect(item.textContent).to.contain(
      'Evaluated by · Own sign-in · Effective'
    );
    const picked: string[] = [];
    el.addEventListener('node-select', (e) =>
      picked.push((e as CustomEvent<string>).detail)
    );
    (item as HTMLButtonElement).click();
    expect(picked).to.deep.equal([AGENT]);
  });

  it('clears a removed or revoked node and offers retry on error', async () => {
    answer = () => json({ detail: 'gone' }, 404);
    let el = await fixture<MapNodeDrawer>(
      html`<map-node .node=${RULE}></map-node>`
    );
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Access changed')
    );
    expect(el.shadowRoot!.querySelector('.primary')).to.equal(null);
    el.remove();
    answer = () => json({}, 500);
    el = await fixture<MapNodeDrawer>(
      html`<map-node .node=${RULE}></map-node>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('[role="alert"]'));
    expect(el.shadowRoot!.textContent).to.contain('Could not read this node.');
  });

  it('Escape asks the host to close', async () => {
    const el = await mount();
    let closed = 0;
    el.addEventListener('node-close', () => closed++);
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    expect(closed).to.equal(1);
  });

  it('discards delayed details and masks a previously known node on access loss', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    expect(root.querySelector('dialog')?.open).to.be.true;
    let reply!: (r: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      reply = resolve;
    });
    (window.fetch as sinon.SinonStub).callsFake(async (url) =>
      String(url).includes('window=7d') ? pending : json({}, 403)
    );
    el.known = details().node;
    el.window = '7d';
    await el.updateComplete;
    expect(root.querySelector('[aria-busy=true]')).to.exist;
    expect(root.querySelector('dl')).to.equal(null);
    el.window = '24h';
    await waitUntil(() => root.textContent!.includes('Access changed'));
    reply(json(details()));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(root.querySelector('h2')!.textContent!.trim()).to.equal(
      'Node details'
    );
    expect(root.querySelector('.primary, dl, .neighbours')).to.equal(null);
  });

  it('keeps focus inside the sheet', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    const last = root.querySelector<HTMLElement>('.primary')!;
    last.focus();
    const tab = new KeyboardEvent('keydown', { key: 'Tab', cancelable: true });
    el.dispatchEvent(tab);
    expect(tab.defaultPrevented).to.equal(true);
    expect(root.activeElement?.localName).to.equal('h2');
  });

  it('pages neighbours forward', async () => {
    let calls = 0;
    answer = () => {
      calls++;
      if (calls === 1) return json(details({ next_cursor: '50' }));
      const page = details();
      page.neighbours[0].id = 'agent:00000000-0000-4000-8000-000000000003';
      page.relations[0].source = page.neighbours[0].id;
      page.relations[0].sign_in = 'shared';
      return json(page);
    };
    const el = await mount();
    const more = [...el.shadowRoot!.querySelectorAll('button')].find((b) =>
      b.textContent!.includes('Show more neighbours')
    )!;
    more.click();
    await waitUntil(
      () => el.shadowRoot!.querySelectorAll('.neighbours li').length === 2
    );
    const url = String((window.fetch as sinon.SinonStub).lastCall.args[0]);
    expect(url).to.contain('cursor=50');
    expect(
      el.shadowRoot!.querySelector('.neighbours li:last-child')!.textContent
    ).to.contain('Shared connection');
  });
});

describe('Node drawer words', () => {
  it('writes argument values as text', () => {
    expect(argumentText({ a: 1 })).to.equal('{"a":1}');
    expect(argumentText(null)).to.equal('None');
    expect(argumentText('<b>')).to.equal('<b>');
  });

  it('says Cannot tell yet without a relation', () => {
    expect(relationWords(undefined)).to.equal('Cannot tell yet');
  });
});
