import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { AllowanceBreakdown } from '../../allowance-api';
import { allowance } from '../../components/allowance-fixture';
import './allowance-view';
import type { AllowanceView } from './allowance-view';

function month(overrides: Partial<AllowanceBreakdown> = {}) {
  const line = (name: string, cost: string, calls: number | null = 3) => ({
    key: calls === null ? 'unmatched' : name,
    name,
    cost_usd: cost,
    calls,
  });
  const unmatched = line('Not matched to a usage record', '0.62', null);
  return {
    period_start: '2026-12-01',
    period_end: '2027-01-01',
    total_usd: '7.62',
    from_allowance_usd: '7.62',
    from_credit_usd: '0',
    metered_since: null,
    not_metered_usd: '0',
    account_wide: true,
    sources: [line('Nightly triage', '7'), unmatched],
    kinds: [line('Flows', '7'), unmatched],
    flows: [line('Nightly triage', '7'), unmatched],
    people: [line('Flows and automation', '7'), unmatched],
    models: [line('Built-in one', '7'), unmatched],
    days: [line('2026-12-03', '7'), unmatched],
    ...overrides,
  };
}

describe('allowance-view', () => {
  let fetchStub: sinon.SinonStub;
  let status: unknown;
  let breakdown: unknown;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test');
    status = allowance();
    breakdown = month();
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      const body = url.includes('/breakdown') ? breakdown : status;
      return new Response(JSON.stringify(body));
    });
  });
  afterEach(() => {
    fetchStub.restore();
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', location.pathname);
  });

  async function mount(): Promise<AllowanceView> {
    const element = await fixture<AllowanceView>(
      html`<allowance-view></allowance-view>`
    );
    await waitUntil(
      () => !element.shadowRoot!.querySelector('sl-spinner'),
      'loaded'
    );
    return element;
  }
  const text = (element: AllowanceView) =>
    element.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  it('shows the amounts, the limit rule and a total that adds up', async () => {
    const element = await mount();
    expect(text(element)).to.contain('$7.62 of $10.00 used, $2.38 left');
    expect(text(element)).to.contain('Nothing stops yet.');
    const cells = Array.from(
      element.shadowRoot!.querySelectorAll('tbody tr td:last-child')
    ).map((cell) => Number(cell.textContent!.trim().slice(1)));
    expect(cells.reduce((sum, value) => sum + value, 0)).to.be.closeTo(
      7.62,
      0.001
    );
    expect(
      element.shadowRoot!.querySelector('tfoot td:last-child')!.textContent
    ).to.contain('$7.62');
  });

  it('groups by another dimension without asking again', async () => {
    const element = await mount();
    const calls = fetchStub.callCount;
    const select = element.shadowRoot!.querySelector('select')!;
    select.value = 'days';
    select.dispatchEvent(new Event('change'));
    await element.updateComplete;
    expect(text(element)).to.contain('3 December 2026');
    expect(fetchStub.callCount).to.equal(calls);
  });

  it('reads the previous month when a message links to it', async () => {
    history.replaceState(null, '', '?period=previous');
    await mount();
    expect(
      fetchStub.args.some(([url]) => String(url).includes('period=previous'))
    ).to.equal(true);
  });

  it('says from when the month was metered', async () => {
    breakdown = month({
      metered_since: '2026-12-10T08:00:00+00:00',
      not_metered_usd: '4.2',
    });
    expect(text(await mount())).to.contain(
      'Metered since 10 December 2026. Before that, $4.20 was used'
    );
  });

  it('says when a member sees only their own lines', async () => {
    breakdown = month({ account_wide: false });
    expect(text(await mount())).to.contain('You see your own use.');
  });

  it('names whom to ask where the reader cannot act', async () => {
    const shown = allowance();
    shown.ways[0] = { ...shown.ways[0], path: null, detail: 'Ask an owner.' };
    status = shown;
    const ways = (await mount()).shadowRoot!.querySelector('.ways')!;
    expect(ways.textContent).to.include('Ask an owner.');
    expect(ways.querySelectorAll('sl-button')).to.have.length(1);
  });

  it('lands on the steps and links each to its page', async () => {
    history.replaceState(null, '', '#own-model');
    const element = await mount();
    const title = element.shadowRoot!.querySelector('#own-model h2')!;
    await waitUntil(() => element.shadowRoot!.activeElement === title);
    const links = Array.from(
      element.shadowRoot!.querySelectorAll('#own-model a')
    ).map((link) => link.getAttribute('href'));
    expect(links).to.deep.equal([
      '/console/models?dialog=add',
      '/console/models',
      '/console/flows/f%201?edit=true',
      '/console/agents/preloop_agent',
    ]);
    expect(text(element)).to.contain(
      'The default now is Built-in one, a built-in model.'
    );
  });

  it('says so when there is no allowance', async () => {
    status = { available: false };
    expect(text(await mount())).to.contain('There is no allowance to show.');
  });
});
