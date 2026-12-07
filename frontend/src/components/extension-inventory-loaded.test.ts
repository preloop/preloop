import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { render } from 'lit';
import './extension-inventory';
import { loadedCell, type ExtensionInventory } from './extension-inventory';
import type {
  ExtensionAggregate,
  ExtensionApprovalState,
  ExtensionPage,
} from '../extension-inventory-api';

// The Loaded cell and telemetry-only rows on Compliance (#2869).

const daysAgo = (days: number): string =>
  new Date(Date.now() - days * 86400000).toISOString();

const inventoried = (
  loaded: ExtensionAggregate['loaded']
): ExtensionAggregate => ({
  agent_kind: 'claude_code',
  extension_kind: 'plugin',
  extension_id: 'preloop@preloop',
  device_count: 1,
  versions: ['0.3.0'],
  source_kinds: ['third_party_marketplace'],
  approval_state: 'unknown',
  loaded,
});
const telemetryOnly = (id = 'example-docs'): ExtensionAggregate => ({
  agent_kind: 'claude_code',
  extension_kind: 'mcp_server',
  extension_id: id,
  device_count: 0,
  versions: [],
  source_kinds: [],
  approval_state: 'unknown',
  effective_state: 'unknown',
  loaded: { seats: 1, last_loaded_at: daysAgo(1) },
  evidence_only: true,
});

async function mount(
  page: ExtensionPage,
  updater: ExtensionInventory['updater'] = async () => {}
): Promise<ExtensionInventory> {
  const element = await fixture<ExtensionInventory>(
    html`<extension-inventory
      .loader=${async () => page}
      .accessLoader=${async () => ({ view: true, manage: true })}
      .updater=${updater}
      .approveAsker=${async () => ({ scope: 'exact' as const, note: null, keepExistingPins: false })}
      .hashLoader=${async () => []}
      .modeLoader=${async () => 'block'}
      .statusLoader=${async () => Promise.reject(new Error('no status'))}
    ></extension-inventory>`
  );
  await waitUntil(() => !!element.shadowRoot?.querySelector('.footer'));
  return element;
}
const page = (...items: ExtensionAggregate[]): ExtensionPage => ({
  items,
  next_cursor: null,
  completeness: 'complete',
});
const text = (node: Element | ShadowRoot | null): string =>
  (node?.textContent ?? '').replace(/\s+/g, ' ').trim();

describe('extension inventory: telemetry evidence', () => {
  // protects=the three Loaded states read as specified; fails_when=a zero
  // count reads as loaded, one seat is pluralised, or "telemetry off"
  // renders text; no_claim=server-side seat counting.
  it('renders seats and time, none in 90 days, or nothing', async () => {
    const host = await fixture<HTMLElement>(html`<div></div>`);
    const now = new Date('2026-12-07T12:00:00Z');
    render(
      loadedCell({ seats: 4, last_loaded_at: '2026-12-05T12:00:00Z' }, now),
      host
    );
    expect(text(host)).to.equal('4 seats, 2d ago');
    render(
      loadedCell({ seats: 1, last_loaded_at: '2026-12-07T09:00:00Z' }, now),
      host
    );
    expect(text(host)).to.equal('1 seat, 3h ago');
    render(loadedCell({ seats: 0, last_loaded_at: null }, now), host);
    expect(text(host)).to.equal('Not in the last 90 days');
    render(loadedCell(null, now), host);
    expect(text(host)).to.equal('');
  });

  // protects=the column appears only when the account has evidence;
  // fails_when=an empty Loaded column shows for accounts without telemetry,
  // or is missing when evidence exists; no_claim=none beyond protects.
  it('shows the Loaded column only with evidence', async () => {
    const off = await mount(page(inventoried(null)));
    expect(text(off.shadowRoot!.querySelector('thead'))).not.to.contain(
      'Loaded'
    );
    const on = await mount(
      page(inventoried({ seats: 1, last_loaded_at: daysAgo(2) }))
    );
    expect(text(on.shadowRoot!.querySelector('thead'))).to.contain('Loaded');
    expect(text(on.shadowRoot!.querySelector('td.loaded'))).to.equal(
      '1 seat, 2d ago'
    );
  });

  // protects=a telemetry-only MCP server is listed with source "Seen in
  // telemetry", no device count, and a decision persists; fails_when=it
  // claims devices, shows a marketplace source, or cannot be decided;
  // no_claim=the server accepting the decision (backend test).
  it('lists telemetry-only servers and accepts a decision', async () => {
    const calls: ExtensionApprovalState[] = [];
    const current = page(
      inventoried({ seats: 0, last_loaded_at: null }),
      telemetryOnly()
    );
    const element = await mount(current, async (_row, state) => {
      calls.push(state);
      current.items[1].approval_state = state;
    });
    const rows = [...element.shadowRoot!.querySelectorAll('tbody tr')];
    const server = rows.find((tr) => text(tr).includes('example-docs'))!;
    expect(text(server.querySelector('td.source'))).to.contain(
      'Seen in telemetry'
    );
    expect(text(server)).to.contain('No device report');
    expect(text(server.querySelector('td.loaded'))).to.contain('1 seat');
    const select = server.querySelector('sl-select') as HTMLElement & {
      value: string;
    };
    select.value = 'approved';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await waitUntil(() => calls.length === 1);
    expect(calls).to.deep.equal(['approved']);
  });

  // protects=with tool details off, a withheld name reads "Name withheld"
  // and keeps its count; fails_when=the placeholder id is shown as if it
  // were an extension name; no_claim=none beyond protects.
  it('shows withheld names as counts without a name', async () => {
    const element = await mount(page(telemetryOnly('redacted')));
    const row = element.shadowRoot!.querySelector('tbody tr')!;
    expect(text(row.querySelector('td.identity'))).to.contain('Name withheld');
    expect(text(row.querySelector('td.identity'))).not.to.contain('redacted');
    expect(text(row.querySelector('td.loaded'))).to.contain('1 seat');
  });

  // protects=with the Loaded column shown, an expanded row's details and
  // hash rows span every header column; fails_when=they keep the colspan of
  // the table without Loaded and leave a short row; no_claim=visual layout
  // beyond the colspan.
  it('spans expanded rows across the Loaded column', async () => {
    const element = await mount(
      page(inventoried({ seats: 1, last_loaded_at: daysAgo(2) }))
    );
    const root = element.shadowRoot!;
    const columns = root.querySelectorAll('thead th').length;
    (root.querySelector('.toggle-details') as HTMLElement).click();
    await waitUntil(() => !!root.querySelector('tr.extension-details'));
    for (const selector of ['tr.extension-details td', 'tr.hashes td']) {
      const cell = root.querySelector(selector);
      expect(cell, selector).to.exist;
      expect(Number(cell!.getAttribute('colspan')), selector).to.equal(columns);
    }
  });
});
