import { setViewport } from '@web/test-runner-commands';
import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import '../../setup-tests';
import { answerConfirmDialog } from '../../utils/test-confirm-dialog';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { ModelActivity } from './model-activity';
import { returnToCase, type ModelRow } from './model-data';
import { afterRemoval, defaultFollowers } from './default-model';
import { providerName, signInFact } from './model-providers';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import './settings/ai-models-view';
import './settings/ai-model-detail-view';
import '../../components/budget-policy-editor';
import type { AIModelDetailView } from './settings/ai-model-detail-view';
import type { AIModelsView } from './settings/ai-models-view';
import type { LitElement } from 'lit';

type Payload = Record<string, unknown>;
const row = {
  id: 'model',
  name: 'Review model',
  provider: 'Custom',
  provider_id: 'custom',
  identifier: 'demo',
  alias: 'custom/demo',
  ownership: 'Account',
  kind: 'llm',
  connection: 'connection',
  health: 'Pending',
  price: 'none',
  credentials: 'Stored',
  rotatable: true,
  configured: 1,
  requests: 1,
  unpriced: 1,
  models: 1,
  failures: 0,
};
const model = {
  id: 'model',
  name: row.name,
  provider_name: 'custom',
  model_identifier: 'demo',
  has_api_key: true,
  model_kind: 'llm',
  api_endpoint: 'https://example.com/v1',
  meta_data: { gateway: { enabled: true, model_alias: 'custom/demo' } },
};
const summary = {
  ai_model_id: 'model',
  model_name: row.name,
  total_requests: 2,
  successful_requests: 2,
  failed_requests: 0,
  unpriced_requests: 0,
  estimated_cost: 2,
  review_runs: 2,
  cost_per_review: 1,
  requests_by_day: [],
  usage_by_session: [],
  token_usage: { total_tokens: 12, prompt_tokens: 5, completion_tokens: 7 },
};
const profile = { id: 'reader', account_id: 'account', permissions: null };
function button(el: Element, label: string): HTMLElement {
  const match = Array.from(
    el.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')
  ).find((n) => n.textContent?.trim() === label);
  expect(match, label).to.exist;
  return match!;
}
function field(el: Element, selector: string, value: string): void {
  const input = el.shadowRoot!.querySelector<HTMLInputElement>(selector)!;
  input.value = value;
  input.dispatchEvent(
    new Event(input.localName === 'sl-select' ? 'sl-change' : 'sl-input', {
      bubbles: true,
      composed: true,
    })
  );
}
const content = (el: Element) => el.shadowRoot!.textContent || '';
const crumb = (el: Element) =>
  el
    .shadowRoot!.querySelector('view-header')
    ?.shadowRoot!.querySelector<HTMLElement>('.page-crumb a');
async function rows(el: Element): Promise<LitElement> {
  const list = () =>
    el.shadowRoot!.querySelector<LitElement>('console-windowed-list');
  await waitUntil(() => !!list()?.shadowRoot?.querySelector('tr[data-id]'));
  await list()!.updateComplete;
  return list()!;
}
const picks = (list: Element) => [
  ...list.shadowRoot!.querySelectorAll('list-select-checkbox'),
];
async function pick(list: Element, id: string): Promise<void> {
  const box = picks(list).find(
    (n) => n.getAttribute('item-id') === id
  ) as LitElement;
  await box.updateComplete;
  const inner = box.shadowRoot!.querySelector<LitElement>('sl-checkbox')!;
  await inner.updateComplete;
  inner.click();
}
async function closeToasts(): Promise<void> {
  const toasts = [...document.querySelectorAll('sl-alert')];
  await Promise.all(toasts.map((toast) => toast.hide()));
  await waitUntil(() => !document.querySelector('sl-alert'));
}
const at = (path: string) => history.replaceState(null, '', path);

describe('Scoped model directory and budgets', () => {
  let original: string;
  let cache: ConsoleReadCache;
  let entries: Partial<ModelRow>[];
  let totals: Payload;
  let pageFacts: Payload;
  let countGate: Promise<void> | undefined;
  let refuseCostSort: boolean;
  let connectionVeto: boolean;
  let alertRead:
    | ((
        path: string,
        params: URLSearchParams
      ) => Response | Promise<Response> | undefined)
    | undefined;
  let paths: string[];
  let writes: { path: string; data: Payload }[];
  let priceEnabled: boolean;
  let failed: boolean;
  let impactFailed: boolean;
  let detached: boolean;
  let replaced: boolean;
  let stored: Payload;
  let defaultChanged: boolean;
  let catalogue: Payload[];
  let pricingGate: Promise<void> | null;
  function session(permissions: string[] | null = null): void {
    cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'operator',
      account: 'account',
      scope: 'account',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions, cache });
  }
  beforeEach(() => {
    original = location.href;
    localStorage.setItem('accessToken', 'local-test');
    invalidateApiCaches();
    setNewConsoleForTest(true);
    session();
    at('/console/models');
    entries = [row];
    totals = {};
    pageFacts = {};
    countGate = undefined;
    refuseCostSort = false;
    connectionVeto = false;
    alertRead = undefined;
    paths = [];
    writes = [];
    priceEnabled = true;
    failed = false;
    impactFailed = false;
    detached = false;
    replaced = false;
    stored = {};
    defaultChanged = false;
    catalogue = [];
    pricingGate = null;
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const path = url.pathname;
      paths.push(path + url.search);
      const params = url.searchParams;
      const alert = alertRead?.(path, params);
      if (alert) return alert;
      const data = typeof init?.body === 'string' ? JSON.parse(init.body) : {};
      if (init?.method && init.method !== 'GET')
        writes.push({ path: path + url.search, data });
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (defaultChanged && 'expected_default_model_id' in data)
        return json({ detail: 'The default model changed meanwhile.' }, 409);
      if (path.endsWith('/me')) return json(profile);
      if (path.endsWith('/features'))
        return json({ features: { model_price_overrides: priceEnabled } });
      if (path.endsWith('/ai-models/directory')) {
        if (failed) return json({}, 503);
        if (refuseCostSort && params.get('sort') === '-cost')
          return json({}, 403);
        if (params.get('count_only')) {
          await countGate;
          return json({
            total: 120,
            matched: 111,
            health: { Pending: 111 },
            providers: ['Custom'],
            cost: null,
            unpriced: 1,
            ...totals,
          });
        }
        return json({
          items: entries,
          next_cursor: null,
          ...pageFacts,
          ...(connectionVeto && params.has('connection')
            ? { cost_withheld: true }
            : {}),
        });
      }
      if (path.endsWith('/catalog-price'))
        return json({ source: 'none', price: {} });
      if (path.endsWith('/ai-models') && (init?.method ?? 'GET') === 'GET')
        return json(
          params.has('default_only')
            ? catalogue.filter((m) => m.is_default)
            : catalogue
        );
      if (path.endsWith('/ai-models')) return json(model);
      if (
        path.endsWith('/ai-models/model/credentials') &&
        init?.method === 'DELETE'
      ) {
        detached = true;
        return new Response(null, { status: 204 });
      }
      if (path.endsWith('/ai-models/model')) {
        if (detached)
          return json({
            ...model,
            has_api_key: false,
            credentials_secret_id: null,
          });
        if (init?.method === 'PUT') {
          replaced = true;
          if ('is_default' in data) stored = { is_default: data.is_default };
        }
        return json({
          ...model,
          ...stored,
          credentials_secret_id: replaced ? 'replacement' : 'previous',
        });
      }
      if (path.endsWith('/pricing') && pricingGate) await pricingGate;
      if (path.endsWith('/pricing'))
        return json({
          ai_model_id: model.id,
          source: 'model_config',
          price: { input_per_1m: 0, output_per_1m: 3 },
          currency: 'USD',
          model_alias: row.alias,
          fetch_supported: false,
        });
      if (path.endsWith('/summary')) return json(summary);
      if (path.endsWith('/used-by'))
        return impactFailed
          ? json({}, 503)
          : json({
              agents: [],
              flows: params.has('following_default')
                ? [{ id: 'flow', name: 'Nightly triage' }]
                : [],
              shared_credential_models: [
                { id: 'other', name: 'Another model' },
              ],
            });
      if (path.endsWith('/runtime-sessions'))
        return json({
          total: 1,
          items:
            params.get('limit') === '0'
              ? []
              : [
                  {
                    id: 'session',
                    title: 'Review',
                    terminal_location: {
                      multiplexer: 'herdr',
                      tab_label: 'Checks',
                    },
                    token_usage: { total_tokens: 1 },
                  },
                ],
        });
      if (path.endsWith('/interactions')) return json({ total: 0, items: [] });
      if (path.endsWith('/pricing-overrides'))
        return json({ id: 'override', ...data });
      if (path === '/api/v1/cost/reprice/reviewed')
        return data.dry_run
          ? json({
              dry_run: true,
              rows_examined: 7,
              rows_updated: 4,
              rows_skipped: 3,
              cost_before: 2,
              cost_after: 3,
              preview_token: 'preview',
            })
          : json({}, 409);
      const budget = {
        id: 'budget',
        name: 'Account',
        subject_type: 'account',
        scope: 'account',
        period: 'monthly',
        hard_limit_usd: 200,
        soft_limit_usd: 160,
        current_spend_usd: 0,
        state: 'Active',
        receipts: [],
        gaps: [],
      };
      if (path.endsWith('/budget/page'))
        return json({
          items: params.has('policy') ? [budget] : [],
          nextCursor: null,
        });
      if (path.endsWith('/budget/count')) return json({ matched: 0, total: 0 });
      if (path.endsWith('/budget/review'))
        return json({
          token: 'review',
          saved: data.token ? budget : null,
          current: 0,
          recipients: 0,
          other_limits: 0,
          sample_refused: false,
        });
      if (path.endsWith('/agents')) return json({ items: [] });
      if (path.includes('dismissal')) return json([]);
      return json({});
    });
  });
  afterEach(() => {
    resetConfirmDialogForTests();
    at(original);
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.removeItem('accessToken');
    localStorage.removeItem('preloop.models.view_mode');
    invalidateApiCaches();
  });
  it('sends the new Models search to both rows and counts on entry and re-entry', async () => {
    at('/console/ai-models?q=custom%2Fdemo');
    const host = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    const directory = host.shadowRoot!.querySelector('model-directory')!;
    const search =
      directory.shadowRoot!.querySelector<HTMLInputElement>(
        'input[type=search]'
      )!;
    const check = async (value: string): Promise<void> => {
      const requests = () =>
        paths
          .filter((path) => path.includes('/directory?'))
          .map((path) => new URL(path, location.origin).searchParams)
          .filter((params) => params.get('q') === value);
      // The names come first, then the full rows and the count.
      const names = () =>
        requests().filter((params) => params.get('include_usage') === 'false');
      await waitUntil(() => requests().length === 3);
      expect(requests().map((p) => p.has('count_only'))).to.have.members([
        false,
        false,
        true,
      ]);
      expect(names()).to.have.length(1);
      expect(search.value).to.equal(value);
    };
    await check('custom/demo');
    at('/console/models?q=Review');
    host.onAfterEnter();
    await check('Review');
    search.value = 'demo';
    search.dispatchEvent(new Event('input'));
    await check('demo');
    expect(location.search).to.equal('?q=demo');
  });

  it('counts independently, keeps last rows during refresh and erases them on a scope change', async () => {
    const host = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    const directory = host.shadowRoot!.querySelector('model-directory')!;
    await waitUntil(() => content(directory).includes('111 of 120 models'));
    expect(
      paths.filter((path) => path.includes('/directory?')).length
    ).to.equal(3);
    failed = true;
    const second = await fixture(html`<model-directory></model-directory>`);
    await waitUntil(() => content(second).includes('Could not load'));
    const table = second.shadowRoot!.querySelector('console-windowed-list')!;
    expect(content(table)).to.include(row.name);
    cache.dispose();
    await waitUntil(
      () => !second.shadowRoot!.querySelector('console-windowed-list')
    );
  });
  it('puts the filters and the sort behind one button on a phone', async () => {
    const original = { width: innerWidth, height: innerHeight };
    await setViewport({ width: 390, height: 844 });
    try {
      const el = await fixture(html`<model-directory></model-directory>`);
      await waitUntil(
        () => !!el.shadowRoot!.querySelector('console-windowed-list')
      );
      const filters = el.shadowRoot!.querySelector('page-filters')!;
      const toggle = filters.shadowRoot!.querySelector<HTMLElement>('.toggle')!;
      const state = el.shadowRoot!.querySelector(
        'select[aria-label="All states"]'
      )!;
      expect(state.checkVisibility()).to.be.false;
      expect(toggle.getAttribute('aria-expanded')).to.equal('false');
      toggle.click();
      await filters.updateComplete;
      expect(state.checkVisibility()).to.be.true;
      const sort = filters.shadowRoot!.querySelector('select')!;
      sort.value = '-name';
      sort.dispatchEvent(new Event('change'));
      await el.updateComplete;
      expect(new URLSearchParams(location.search).get('sort')).to.equal(
        '-name'
      );
      state.dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'Escape',
          bubbles: true,
          composed: true,
        })
      );
      await filters.updateComplete;
      expect(state.checkVisibility()).to.be.false;
      expect(filters.shadowRoot!.activeElement).to.equal(toggle);
    } finally {
      await setViewport(original);
    }
  });
  it('shows the names while usage is read, and the amounts in the same row', async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    const base = window.fetch;
    window.fetch = async (input, init) => {
      const url = String(input);
      if (url.includes('/directory?') && !url.includes('include_usage=false'))
        await gate;
      return base(input, init);
    };
    try {
      const el = await fixture(html`<model-directory></model-directory>`);
      const rows = () =>
        el.shadowRoot!.querySelector('console-windowed-list')?.shadowRoot;
      await waitUntil(() => rows()?.textContent?.includes(row.name));
      expect(rows()!.querySelector('[data-pending-cell]')).to.exist;
      expect(content(el)).not.to.include('Unknown cost');
      expect(
        el.shadowRoot!.querySelector('.figures'),
        'the line above the list holds its place'
      ).to.exist;
      const top = rows()!.querySelector('[data-id]')!.getBoundingClientRect();
      release();
      await waitUntil(() => !rows()!.querySelector('[data-pending-cell]'));
      const after = rows()!.querySelector('[data-id]')!.getBoundingClientRect();
      expect(after.top).to.be.closeTo(top.top, 0.5);
      expect(after.height).to.be.closeTo(top.height, 0.5);
    } finally {
      window.fetch = base;
    }
  });
  describe('failures since acknowledgement', () => {
    const start = '2026-09-01T00:00:00Z';
    const end = '2026-09-15T00:00:00Z';
    const marked = '2026-09-14T09:00:00';
    const latest = '2026-09-14T12:00:00';
    const alias = 'custom/former';
    const group = (name = alias, time = latest) => ({
      alias: name,
      last_failure_at: time,
      failed_requests: 4,
      failed_requests_since: null as number | null,
    });
    const marker = (name = alias, time = marked, reason = 'fixed') => ({
      item_id: 'model:' + name,
      fingerprint: 'last:' + time,
      reason,
    });
    const failure = {
      ...row,
      requests: 9,
      failures: 4,
      health: 'Failing',
      last_failure: latest,
      alias_failures: [group()],
      cost: 16.78,
      unpriced: 0,
    };
    let markers: ReturnType<typeof marker>[];
    let groups: ReturnType<typeof group>[];
    let batch: () => Response | Promise<Response>;
    let fallback: () => Response | Promise<Response>;
    const batches = (): URL[] =>
      paths
        .filter((p) => p.includes('/failure-counts?'))
        .map((p) => new URL(p, location.origin));
    const mount = (): Promise<LitElement> =>
      fixture(html`<model-directory></model-directory>`);
    const table = (el: Element): Element =>
      el.shadowRoot!.querySelector('console-windowed-list')!;
    const since = (el: Element): string | undefined =>
      el
        .shadowRoot!.querySelector('[data-testid="since-marker"]')
        ?.textContent?.replace(/\s+/g, ' ')
        .trim();
    const click = (el: Element, label: string): void =>
      [...el.shadowRoot!.querySelectorAll('button')]
        .find((b) => b.textContent!.trim() === label)!
        .click();
    const usage = async (): Promise<AIModelDetailView> => {
      at(
        '/console/models/model?tab=usage&back=%2Fconsole%2Fmodels%3Fhealth%3DFailing'
      );
      return fixture(
        html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
      );
    };
    function hold(): (response: Response) => void {
      let release!: (response: Response) => void;
      const gate = new Promise<Response>((resolve) => (release = resolve));
      batch = () => gate;
      return release;
    }
    beforeEach(() => {
      session(['view_ai_models', 'view_cost']);
      entries = [failure];
      totals = { cost: 16.78, prior_cost: 8.9, cost_withheld: false };
      pageFacts = {
        period_start: start,
        period_end: end,
        cost_withheld: false,
      };
      markers = [marker()];
      groups = [group()];
      batch = () => Response.json({ model: 2 });
      fallback = () => Response.json({ models: [] });
      alertRead = (path, params) => {
        if (path.endsWith('/attention/dismissals'))
          return Response.json({ items: markers });
        if (path.endsWith('/overview/failure-counts')) return batch();
        if (path.endsWith('/overview')) return fallback();
        if (path.endsWith('/summary'))
          return Response.json({
            ...summary,
            ...pageFacts,
            failed_requests: 4,
            total_requests: 6,
            last_failure_alias: alias,
            last_failure_at: latest,
            alias_failures: groups,
            unpriced_requests: 1,
            failed_requests_since: params.has('failed_since') ? 2 : null,
          });
        return undefined;
      };
    });

    it('holds the matching count in rows and cards with one scoped batch', async () => {
      markers = [marker(alias, marked, 'expected'), marker('other')];
      entries.push(
        { ...failure, id: 'second', alias_failures: [group('other')] },
        { ...failure, id: 'shared', ownership: 'Shared' },
        { ...failure, id: 'unmarked', alias_failures: [group('different')] }
      );
      const el = await mount();
      const list = table(el);
      const text = '2 failed since marked expected';
      await waitUntil(() => since(list) === text, 'initial row count');
      const [request] = batches();
      expect(request.searchParams.getAll('failed_since')).to.deep.equal([
        'model:' + marked,
        'second:' + marked,
      ]);
      expect(request.searchParams.get('start_date')).to.equal(start);
      expect(request.searchParams.get('end_date')).to.equal(end);
      const height = (): number =>
        list.shadowRoot!.querySelector('tr.data')!.getBoundingClientRect()
          .height;
      const rowHeight = height();
      const release = hold();
      click(el, 'Refresh');
      await waitUntil(() => batches().length === 2);
      expect(since(list)).to.equal(text);
      expect(height()).to.equal(rowHeight);
      click(el, 'Cards view');
      try {
        await waitUntil(() => content(list).includes('Details and actions'));
        const cardHeight = height();
        expect(since(list)).to.equal(text);
        release(Response.json({ model: 3 }));
        await waitUntil(() => since(list)?.startsWith('3 failed') === true);
        expect(height()).to.equal(cardHeight);
        expect(content(list)).to.include('4 of 9');
      } finally {
        click(el, 'List view');
      }
      await waitUntil(() => !content(list).includes('Details and actions'));
      expect(since(list)).to.equal('3 failed since marked expected');
      expect(height()).to.equal(rowHeight);
      expect(batches()).to.have.length(2);
      expect(paths.some((p) => /\/summary|\/overview\?/.test(p))).to.be.false;
    });

    it('keeps Usage steady through a refresh and drops the count on range change', async () => {
      const el = await usage();
      await waitUntil(() => since(el) === '2 failed since fix');
      const height = (): number =>
        el.shadowRoot!.querySelector('.badge-row')!.getBoundingClientRect()
          .height;
      const before = height();
      const release = hold();
      const refreshing = el['loadData']();
      await waitUntil(() => batches().length === 2, 'targeted count refresh');
      expect(since(el)).to.equal('2 failed since fix');
      expect(height()).to.equal(before);
      release(Response.json({ model: 3 }));
      await refreshing;
      await el.updateComplete;
      expect(since(el)).to.equal('3 failed since fix');
      expect(height()).to.equal(before);
      expect(el.shadowRoot!.querySelector('[data-testid=unpriced-attention]'))
        .to.exist;
      expect(el.shadowRoot!.querySelector('[data-testid=dismiss-model]')).to
        .exist;
      expect(paths.filter((p) => p.includes('/summary?'))).to.have.length(2);
      expect(paths.some((p) => /interactions|runtime-sessions/.test(p))).to.be
        .false;
      const next = hold();
      el.shadowRoot!.querySelector('time-range-select')!.dispatchEvent(
        new CustomEvent('range-change', { detail: { value: 'last-7' } })
      );
      await waitUntil(() => batches().length === 3);
      expect(since(el)).to.be.undefined;
      expect(crumb(el)?.getAttribute('href')).to.equal(
        '/console/models?health=Failing'
      );
      next(Response.json({ model: 1 }));
      await waitUntil(() => since(el) === '1 failed since fix');
    });

    it('matches only the active alias and marker and prefers an explicit zero', async () => {
      const el = await mount();
      const list = table(el);
      await waitUntil(() => since(list) === '2 failed since fix');
      const changed = '2026-09-14T10:00:00';
      markers = [marker(alias, changed, 'snoozed')];
      const first = hold();
      click(el, 'Refresh');
      await waitUntil(() => batches().length === 2);
      expect(since(list)).to.be.undefined;
      first(Response.json({ model: 1 }));
      await waitUntil(() => since(list) === '1 failed since snooze');

      // The newest alias is already fixed. Another one still needs attention.
      markers = [marker(alias, latest), marker('other', changed)];
      const other = group('other', '2026-09-14T11:00:00');
      entries = [{ ...failure, alias_failures: [group(), other] }];
      const second = hold();
      click(el, 'Refresh');
      await waitUntil(() => batches().length === 3);
      expect(since(list)).to.be.undefined;
      expect(batches()[2].searchParams.get('failed_since')).to.equal(
        'model:' + changed
      );
      second(Response.json({ model: 4 }));
      await waitUntil(() => since(list) === '4 failed since fix');

      other.failed_requests_since = 0;
      click(el, 'Refresh');
      await waitUntil(() => content(list).includes('Acknowledged'));
      expect(content(list)).to.include('Marked fixed');
      expect(content(list)).not.to.include('Failing');
      expect(since(list)).to.be.undefined;
      markers = [marker(alias, latest), marker('other', other.last_failure_at)];
      click(el, 'Refresh');
      await waitUntil(() => since(list) === undefined);
      expect(batches()).to.have.length(3);
      expect(content(list)).to.include('Acknowledged');
    });

    it('removes omitted and failed counts and ignores a late fallback veto', async () => {
      const el = await mount();
      const list = table(el);
      await waitUntil(() => since(list) === '2 failed since fix');
      batch = () => Response.json({});
      click(el, 'Refresh');
      await waitUntil(() => since(list) === undefined);
      let release!: (response: Response) => void;
      const gate = new Promise<Response>((resolve) => (release = resolve));
      batch = () => Response.json({}, { status: 404 });
      fallback = () => gate;
      click(el, 'Refresh');
      await waitUntil(() => paths.some((p) => p.includes('/overview?')));
      batch = () => Response.json({ model: 3 });
      click(el, 'Refresh');
      await waitUntil(() => since(list) === '3 failed since fix');
      const late = Response.json({
        cost_withheld: true,
        models: [{ ai_model_id: 'model', failed_requests_since: 9 }],
      });
      release(late);
      await waitUntil(() => late.bodyUsed);
      expect(since(list)).to.equal('3 failed since fix');
      expect(content(el)).to.include('$8.90 prior period');
      batch = () => Response.json({}, { status: 503 });
      click(el, 'Refresh');
      await waitUntil(() => since(list) === undefined);
      expect(content(list)).to.include('Failing');
      expect(content(el)).to.include('$8.90 prior period');
    });

    it('honors a current fallback veto and count refusals across both periods', async () => {
      const el = await mount();
      const list = table(el);
      await waitUntil(() => since(list) === '2 failed since fix');
      expect(content(el)).to.include('$8.90 prior period');
      batch = () => Response.json({}, { status: 404 });
      fallback = () =>
        Response.json({
          models: [
            {
              ai_model_id: 'model',
              failed_requests_since: 0,
              cost_withheld: true,
            },
          ],
        });
      click(el, 'Refresh');
      await waitUntil(() => content(list).includes('Acknowledged'));
      const withheld = (): void => {
        expect(content(el)).to.include('Cost withheld');
        expect(content(el) + content(list)).not.to.include('$');
        expect(content(el)).not.to.include('prior period');
      };
      withheld();
      for (const status of [401, 403]) {
        const release = hold();
        click(el, 'Refresh');
        await waitUntil(() => content(el).includes('$8.90 prior period'));
        release(Response.json({ error: {} }, { status }));
        await waitUntil(() => content(el).includes('Cost withheld'));
        expect(since(list)).to.be.undefined;
        withheld();
      }
    });

    it('skips provider totals and old rows without recorded aliases', async () => {
      at('/console/models/providers');
      const providers = await mount();
      await waitUntil(() => content(table(providers)).includes('Review model'));
      at('/console/models');
      entries = [{ ...row, unpriced: 0, failures: 4, last_failure: latest }];
      const el = await mount();
      await waitUntil(() => content(table(el)).includes('Review model'));
      expect(paths.some((p) => /dismissals|overview|summary/.test(p))).to.be
        .false;
    });

    it('rejects late Usage replies after a marker change or scope loss', async () => {
      const el = await usage();
      await waitUntil(() => since(el) === '2 failed since fix');
      const late = hold();
      const old = el['loadData']();
      await waitUntil(() => batches().length === 2);
      groups = [group('other')];
      markers = [marker('other')];
      const next = hold();
      const current = el['loadData']();
      await waitUntil(() => batches().length === 3);
      expect(since(el)).to.be.undefined;
      next(Response.json({ model: 4 }));
      await current;
      late(Response.json({}, { status: 403 }));
      await old;
      await el.updateComplete;
      expect(since(el)).to.equal('4 failed since fix');
      expect(content(el)).to.include('$1.00');
      markers = [marker('other', '2026-09-14T11:00:00')];
      const finish = hold();
      const stale = el['loadData']();
      await waitUntil(() => batches().length === 4);
      expect(since(el)).to.be.undefined;
      session([]);
      finish(Response.json({ model: 8 }));
      await stale;
      await el.updateComplete;
      expect(since(el)).to.be.undefined;
      expect(content(el)).not.to.include('review runs');
    });

    it('keeps Usage alerts independent of omitted counts and withheld spend', async () => {
      groups[0].failed_requests_since = 0;
      const el = await usage();
      await waitUntil(() =>
        el.shadowRoot!.querySelector('[data-testid="model-attention"]')
      );
      expect(since(el)).to.be.undefined;
      expect(batches()).to.be.empty;
      groups = [group()];
      batch = () => Response.json({});
      await el['loadData']();
      await el.updateComplete;
      expect(since(el)).to.be.undefined;
      batch = () => Response.json({ model: 2 });
      await el['loadData']();
      await el.updateComplete;
      expect(since(el)).to.equal('2 failed since fix');
      batch = () => Response.json({}, { status: 403 });
      await el['loadData']();
      await el.updateComplete;
      expect(since(el)).to.be.undefined;
      expect(content(el)).to.include('Withheld');
      expect(content(el)).not.to.include('$1.00');
      expect(el.shadowRoot!.querySelector('[data-testid=unpriced-attention]'))
        .to.exist;
      markers = [marker(alias, latest, 'expected')];
      await el['loadData']();
      await el.updateComplete;
      expect(batches()).to.have.length(3);
      expect(el.shadowRoot!.querySelector('sl-menu-item[value=fixed]')).to.be
        .null;
      expect(
        el.shadowRoot!.querySelector('sl-menu-item[value=unpriced-expected]')
      ).to.exist;
    });

    it('counts only appended rows and combines their markers on refresh', async () => {
      markers.push(marker('second'));
      pageFacts.next_cursor = 'next';
      const originalRead = alertRead!;
      alertRead = (path, params) =>
        path.endsWith('/directory') && params.has('cursor')
          ? Response.json({
              ...pageFacts,
              next_cursor: null,
              items: [
                { ...failure, id: 'later', alias_failures: [group('second')] },
              ],
            })
          : originalRead(path, params);
      batch = () => Response.json({ model: 2, later: 1 });
      const el = await mount();
      const list = table(el);
      await waitUntil(() => since(list) === '2 failed since fix');
      click(list, 'Load more');
      await waitUntil(() => content(list).includes('1 failed'));
      expect(batches()[1].searchParams.getAll('failed_since')).to.deep.equal([
        'later:' + marked,
      ]);
      expect(paths.filter((p) => p.includes('/dismissals'))).to.have.length(1);
      const release = hold();
      click(el, 'Refresh');
      await waitUntil(() => batches().length === 3);
      expect(batches()[2].searchParams.getAll('failed_since')).to.deep.equal([
        'model:' + marked,
        'later:' + marked,
      ]);
      expect(content(list)).to.include('1 failed');
      release(Response.json({ later: 5 }));
      await waitUntil(() => content(list).includes('5 failed'));
      expect(content(list)).not.to.include('2 failed');
      expect(batches()).to.have.length(3);
    });

    it('does not fall back after leaving the directory account', async () => {
      const release = hold();
      const el = await mount();
      await waitUntil(() => batches().length === 1);
      session([]);
      const late = Response.json({}, { status: 404 });
      release(late);
      await el.updateComplete;
      await new Promise<void>((resolve) =>
        requestAnimationFrame(() => resolve())
      );
      expect(content(el)).to.include('You cannot view models');
      expect(paths.some((p) => p.includes('/overview?'))).to.be.false;
    });

    it('reads a scoped Usage fallback only on the Usage tab', async () => {
      at('/console/models/model');
      const el = await fixture<AIModelDetailView>(
        html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
      );
      await waitUntil(() => content(el).includes('Review usage'));
      expect(paths.some((p) => /dismissals|overview/.test(p))).to.be.false;
      batch = () => Response.json({}, { status: 404 });
      fallback = () =>
        Response.json({
          cost_withheld: true,
          models: [{ ai_model_id: 'model', failed_requests_since: 2 }],
        });
      el.onBeforeEnter({ params: { modelId: 'model' }, search: '?tab=usage' });
      await waitUntil(() => since(el) === '2 failed since fix');
      expect(content(el)).to.include('Withheld');
      expect(content(el)).not.to.include('$1.00');
      const overview = paths.find((p) => p.includes('/overview?'))!;
      expect(new URL(overview, location.origin).search).to.equal(
        batches()[0].search
      );
      expect(batches()[0].searchParams.get('start_date')).to.equal(start);
      const release = hold();
      const late = el['loadData']();
      await waitUntil(() => batches().length === 2);
      expect(since(el)).to.equal('2 failed since fix');
      release(Response.json({ model: 3 }));
      await late;
      await el.updateComplete;
      expect(since(el)).to.equal('3 failed since fix');
    });
  });

  describe('directory spend', () => {
    const table = (el: Element) =>
      el.shadowRoot!.querySelector('console-windowed-list')!;
    const mount = () =>
      fixture<LitElement>(html`<model-directory></model-directory>`);
    const refresh = (el: Element) =>
      [...el.shadowRoot!.querySelectorAll('button')]
        .find((button) => button.textContent?.trim() === 'Refresh')!
        .click();
    const hidden = (el: Element) => {
      expect(content(el)).to.include('2 requests');
      expect(content(el)).to.include('Cost withheld');
      expect(content(el) + content(table(el))).not.to.include('$');
      expect(content(el)).not.to.include('prior period');
      expect(table(el).shadowRoot!.querySelector('option[value=cost]')).to.be
        .null;
    };
    it('counts a finished request on its row, with the time of the message', async () => {
      const el = await mount();
      await waitUntil(() => (el as any).pager?.rows.length);
      const shown = (el as any).pager.rows[0];
      const before = shown.requests;
      (el as any).noteRequest({
        type: 'model_gateway_call',
        timestamp: '2026-12-22T00:00:00Z',
        payload: { ai_model_id: shown.id, total_tokens: 10 },
      });
      expect(shown.requests).to.equal(before + 1);
      expect(shown.last_request).to.equal('2026-12-22T00:00:00Z');
    });

    beforeEach(() => {
      pageFacts = { cost_withheld: false };
      totals = {
        requests: 2,
        cost: 16.78,
        prior_cost: 8.9,
        cost_withheld: false,
      };
      entries = [
        {
          ...row,
          tokens: 55,
          price: 'override',
          quote: true,
          cost: 16.78,
          cost_withheld: false,
        },
      ];
    });

    it('keeps tariffs and repair available to an editor without spend, even on old replies', async () => {
      session(['view_ai_models', 'edit_ai_models']);
      at('/console/models?sort=-cost&unpriced=true');
      pageFacts = {};
      delete totals.cost_withheld;
      const { directory, details } = await expandModel();
      hidden(directory);
      expect(content(table(directory))).to.include('55');
      expect(content(table(directory))).to.include('Account override');
      expect(details.querySelector('a[href*="pricing=edit"]')).to.exist;
      expect(paths.some((path) => path.includes('sort=-cost'))).to.be.false;
      expect(location.search).to.include('unpriced=true');
      [...directory.shadowRoot!.querySelectorAll('button')]
        .find((b) => b.textContent?.trim() === 'Cards view')!
        .click();
      await waitUntil(() =>
        content(table(directory)).includes('Details and actions')
      );
      hidden(directory);
      [...directory.shadowRoot!.querySelectorAll('button')]
        .find((b) => b.textContent?.trim() === 'List view')!
        .click();
    });

    it('requires both fresh answers and clears amounts after either veto or a failed refresh', async () => {
      const directory = await mount();
      await waitUntil(() => content(directory).includes('$8.90 prior period'));
      expect(content(table(directory))).to.include('$16.78');
      const query = {
        resource: 'models',
        filters: { group: 'false' },
        range: 'last-30',
        sort: 'name',
      };
      const saved = cache.peek<{ items: ModelRow[] }>({
        ...query,
        cursor: null,
      })!.value;
      const totalsHit = cache.peek<Payload>({
        ...query,
        resource: 'models.count',
      })!.value;
      expect(saved.items[0].cost).to.be.null;
      expect(totalsHit.cost).to.be.null;
      expect(totalsHit.prior_cost).to.be.null;
      let release!: () => void;
      countGate = new Promise((resolve) => (release = resolve));
      totals.cost_withheld = true;
      entries[0] = { ...entries[0], name: 'Updated model' };
      refresh(directory);
      await waitUntil(() =>
        content(table(directory)).includes('Updated model')
      );
      expect(content(directory) + content(table(directory))).not.to.include(
        '$'
      );
      release();
      await waitUntil(() => content(directory).includes('Cost withheld'));
      hidden(directory);
      totals.cost_withheld = false;
      entries[0] = {
        ...entries[0],
        cost_withheld: true,
        name: 'Restricted model',
      };
      refresh(directory);
      await waitUntil(() =>
        content(table(directory)).includes('Restricted model')
      );
      hidden(directory);
      entries[0] = { ...entries[0], cost_withheld: false, cost: 0 };
      totals.cost = 0;
      refresh(directory);
      await waitUntil(() => content(table(directory)).includes('$0.00'));
      expect(content(directory)).to.include('$0.00');
      failed = true;
      const back = await mount();
      await waitUntil(() => content(back).includes('Could not load'));
      expect(content(table(back))).to.include('Restricted model');
      expect(content(back) + content(table(back))).not.to.include('$');
    });

    it('applies a grouped veto to an expanded connection without hiding the quote', async () => {
      at('/console/models/providers');
      totals.cost_withheld = true;
      const { directory, details } = await expandModel();
      hidden(directory);
      expect(details.textContent).to.include('Catalog prices can be refreshed');
      totals.cost_withheld = false;
      const nested = details.querySelector('model-directory')!;
      await waitUntil(
        () => !!table(nested) && content(table(nested)).includes(row.name)
      );
      expect(content(table(nested))).not.to.include('$');
      refresh(directory);
      await waitUntil(() => content(table(nested)).includes('$16.78'));
      connectionVeto = true;
      refresh(directory);
      await waitUntil(() => content(directory).includes('Cost withheld'));
      hidden(directory);
      expect(content(table(nested))).not.to.include('$');
    });

    it('clears the first page and totals when a continuation withholds spend', async () => {
      pageFacts.next_cursor = 'next';
      const directory = await mount();
      await waitUntil(() => content(directory).includes('$8.90 prior period'));
      pageFacts = { cost_withheld: true };
      entries = [{ ...entries[0], id: 'later', name: 'Later model' }];
      table(directory).dispatchEvent(new CustomEvent('load-more'));
      await waitUntil(() => content(table(directory)).includes('Later model'));
      hidden(directory);
      expect(content(table(directory))).to.include(row.name);
    });

    it('withholds old numeric answers without an affirmative current decision', async () => {
      pageFacts = {};
      delete totals.cost_withheld;
      const directory = await mount();
      await waitUntil(() => content(directory).includes('111 of 120 models'));
      expect(content(directory)).to.include('Unknown cost');
      expect(content(directory) + content(table(directory))).not.to.include(
        '$'
      );
    });

    it('recovers a refused cost sort without losing access to models', async () => {
      at('/console/models?sort=-cost');
      refuseCostSort = true;
      pageFacts.cost_withheld = true;
      const directory = await mount();
      await waitUntil(() => content(directory).includes('111 of 120 models'));
      hidden(directory);
      expect(cache.disposed).to.be.false;
      expect(location.search).not.to.include('sort=-cost');
    });
  });

  async function expandModel(): Promise<{
    directory: LitElement;
    details: HTMLElement;
  }> {
    const directory = await fixture<LitElement>(
      html`<model-directory></model-directory>`
    );
    const table = directory.shadowRoot!.querySelector('console-windowed-list')!;
    const expand = () =>
      table.shadowRoot!.querySelector<HTMLButtonElement>('.action button');
    await waitUntil(() => !!expand());
    expand()!.click();
    await table.updateComplete;
    return {
      directory,
      details: table.shadowRoot!.querySelector<HTMLElement>('.details')!,
    };
  }

  for (const page of ['Models', 'Providers']) {
    it(`focuses the ${page} heading on entry and leaves later focus alone`, async () => {
      at(page === 'Models' ? '/console/models' : '/console/models/providers');
      const host = await fixture<AIModelsView>(
        html`<ai-models-view></ai-models-view>`
      );
      const directory = host.shadowRoot!.querySelector('model-directory')!;
      const root = directory.shadowRoot!;
      const title = root
        .querySelector('view-header')!
        .shadowRoot!.querySelector('h1')!;
      expect(title.textContent!.trim()).to.equal(page);
      expect(title.matches(':focus')).to.equal(true);
      const search =
        root.querySelector<HTMLInputElement>('input[type=search]')!;
      search.focus();
      await waitUntil(() => content(directory).includes('111 of 120'));
      expect(search.matches(':focus')).to.equal(true);
    });
  }

  it('explains sign-in failure without repeating visible columns or suggesting removal as repair', async () => {
    await setViewport({ width: 1440, height: 900 });
    entries = [
      { ...row, health: 'Failing', credentials: 'Repair', failures: 1 },
    ];
    const { details } = await expandModel();
    expect(details.innerText).to.include('Sign-in failed');
    expect(details.innerText).to.include('replace the API key for this model');
    await waitUntil(() => !details.innerText.includes('Provider ·'));
    expect(details.innerText).not.to.match(
      /(Health|Price|Provider|Cost|Tokens) ·/
    );
    const actions = [...details.querySelectorAll('sl-button')];
    expect(actions[0].textContent!.trim()).to.equal('Rotate credential');
    expect(details.querySelector('a[href*="tab=usage"]')).to.exist;
    const removal = details.querySelector('details')!;
    expect(removal.open).to.be.false;
    expect(
      removal.querySelectorAll('sl-button[variant=danger][outline]')
    ).to.have.length(2);
    expect(details.innerText).not.to.include('Delete model');
    expect(details.innerText).not.to.include('Remove credential');
    expect(writes).to.be.empty;
  });

  for (const [width, pane] of [
    [390, 340],
    [820, 720],
    [1440, 550],
  ]) {
    it(`keeps hidden model facts in a ${pane}px pane at ${width}px`, async () => {
      await setViewport({ width, height: 900 });
      entries = [
        { ...row, health: 'Failing', failures: 1, tokens: 92, cost: null },
      ];
      const { directory, details } = await expandModel();
      directory.style.width = pane + 'px';
      await waitUntil(() => details.innerText.includes('Provider · Custom'));
      expect(details.innerText).to.contain('Tokens · 92');
      expect(details.innerText).to.contain('Cost · Unknown');
      expect(details.innerText).not.to.include('Health ·');
      expect(details.innerText).not.to.include('Sign-in failed');
      expect(details.innerText).to.include('selected period');
      if (width === 1440) {
        directory.style.width = '1100px';
        await waitUntil(() => !details.innerText.includes('Tokens ·'));
      }
    });
  }

  it('uses the available repair path without requesting a key for another sign-in type', async () => {
    entries = [
      { ...row, credentials: 'Repair', rotatable: false, requests: null },
    ];
    const { details } = await expandModel();
    expect(details.innerText).to.include('Sign-in failed');
    expect(details.innerText).to.include('sign-in settings in Edit model');
    expect(details.textContent).not.to.include('Rotate credential');
    expect(details.textContent).not.to.include('0 failed');
  });

  it('keeps review available without edit rights or price overrides', async () => {
    session(['view_ai_models']);
    priceEnabled = false;
    entries = [{ ...row, credentials: 'Repair', health: 'Failing' }];
    const { details } = await expandModel();
    expect(details.innerText).to.include('Sign-in failed');
    expect(details.innerText).to.include('account admin');
    expect(details.innerText).to.include('Review alerts');
    expect(details.querySelector('sl-button, details')).to.equal(null);
    expect(details.textContent).not.to.include('Edit price');
    expect(writes).to.be.empty;
  });

  async function removalTrigger(
    label: string
  ): Promise<{ trigger: HTMLElement; directory: LitElement }> {
    await setViewport({ width: 390, height: 844 });
    const { details, directory } = await expandModel();
    details.querySelector('details')!.open = true;
    const trigger = [...details.querySelectorAll('sl-button')].find(
      (b) => b.textContent!.trim() === label
    );
    expect(trigger, label).to.exist;
    return { trigger: trigger!, directory };
  }
  for (const action of ['Remove credential', 'Delete model']) {
    it(`requires shared confirmation for ${action} and cancels it on scope loss`, async () => {
      const { trigger } = await removalTrigger(action);
      trigger.click();
      const dialog = () =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog[open]');
      await waitUntil(() => !!dialog());
      expect(dialog()!.getAttribute('role')).to.equal('alertdialog');
      for (const button of dialog()!.querySelectorAll('sl-button')) {
        expect(button.offsetHeight).to.be.at.least(44);
      }
      expect(dialog()!.textContent).to.contain(row.name);
      expect(dialog()!.textContent).to.contain('Visible flows and agents');
      expect(dialog()!.textContent).to.contain('What this allows');
      expect(dialog()!.textContent).to.contain(
        action === 'Remove credential' ? 'keeps' : 'cannot be undone'
      );
      cache.dispose();
      await waitUntil(() => !dialog());
      expect(writes).to.be.empty;
    });

    it(`sends only the confirmed ${action} operation`, async () => {
      const { trigger } = await removalTrigger(action);
      trigger.click();
      await answerConfirmDialog(false);
      expect(writes).to.be.empty;
      trigger.click();
      await answerConfirmDialog(true);
      await waitUntil(() => writes.length > 0);
      expect(writes.map((r) => r.path)).to.deep.equal([
        '/api/v1/ai-models/model' +
          (action === 'Remove credential' ? '/credentials' : ''),
      ]);
    });
  }

  it('defers heading focus to a deep-linked form', async () => {
    at('/console/models?dialog=add');
    const directory = await fixture<LitElement>(
      html`<model-directory></model-directory>`
    );
    const title = directory
      .shadowRoot!.querySelector('view-header')!
      .shadowRoot!.querySelector('h1')!;
    expect(title.matches(':focus')).to.equal(false);
    expect(directory.shadowRoot!.querySelector('add-model')).to.exist;
  });

  it('drops the scoped confirmation when leaving the directory', async () => {
    const { trigger, directory } = await removalTrigger('Delete model');
    trigger.click();
    await waitUntil(
      () =>
        !!document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog[open]')
    );
    directory.remove();
    await waitUntil(
      () =>
        !document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog')
    );
    expect(writes).to.be.empty;
  });

  it('only repeats provider facts that would be lost and does not steal focus in a nested list', async () => {
    at('/console/models/providers');
    await setViewport({ width: 1440, height: 900 });
    const { details, directory } = await expandModel();
    const trigger = details.parentElement!.querySelector('button')!;
    trigger.focus();
    await waitUntil(
      () =>
        !!details
          .querySelector('model-directory')
          ?.shadowRoot?.querySelector('console-windowed-list')
          ?.shadowRoot?.querySelector('.data')
    );
    expect(trigger.matches(':focus')).to.equal(true);
    await waitUntil(() => !details.innerText.includes('Sign-in ·'));
    expect(details.innerText).not.to.include('Price source ·');
    directory.style.width = '550px';
    await waitUntil(() =>
      details.innerText.includes('Sign-in · 1 stored credential')
    );
    expect(details.innerText).to.include('Price source · No price');
  });

  it('requires a new impact check after refusal and verifies the detached credential', async () => {
    impactFailed = true;
    const { directory, details } = await expandModel();
    details.querySelector('details')!.open = true;
    const trigger = details.querySelector<HTMLElement>(
      'sl-button[variant=danger]'
    )!;
    trigger.click();
    await waitUntil(() => content(directory).includes('Could not check'));
    expect(writes).to.be.empty;
    expect(document.querySelector('confirm-dialog')).to.equal(null);
    impactFailed = false;
    button(directory, 'Try again').click();
    const question = await answerConfirmDialog(true);
    expect(question).to.include(
      'Other models that keep this sign-in · Another model'
    );
    await waitUntil(() =>
      content(directory).includes('Credential removed from Review model')
    );
    expect(paths.filter((path) => path.endsWith('/used-by'))).to.have.length(2);
    expect(writes).to.have.length(1);
  });

  it('never sends a blank replacement or turns it into removal', async () => {
    const { directory, details } = await expandModel();
    const trigger = [...details.querySelectorAll('sl-button')].find(
      (b) => b.textContent!.trim() === 'Rotate credential'
    )!;
    trigger.click();
    await waitUntil(() => content(directory).includes('Visible flows'));
    field(directory, 'sl-input', '   ');
    button(directory, 'Rotate credential').click();
    await waitUntil(() =>
      content(directory).includes('Enter a replacement key.')
    );
    expect(writes).to.be.empty;
    button(directory, 'Cancel').click();
    expect(trigger.matches(':focus-within')).to.equal(true);
  });

  it('keeps rotation, removal and deletion within their respective permissions', async () => {
    session(['view_ai_models', 'delete_ai_models']);
    entries = [
      { ...row, ownership: 'Built-in' },
      { ...row, id: 'second', ownership: 'Shared' },
      { ...row, id: 'third' },
    ];
    const { details, directory } = await expandModel();
    expect(details.querySelector('sl-button')).to.equal(null);
    const list = directory.shadowRoot!.querySelector('console-windowed-list')!;
    const expand =
      list.shadowRoot!.querySelectorAll<HTMLButtonElement>('.action button');
    expand[1].click();
    await list.updateComplete;
    expect(list.shadowRoot!.querySelector('.details sl-button')).to.equal(null);
    expand[2].click();
    await list.updateComplete;
    const actions = [
      ...list.shadowRoot!.querySelectorAll('.details sl-button'),
    ];
    expect(actions.map((a) => a.textContent!.trim())).to.deep.equal([
      'Delete model',
    ]);
    expect(writes).to.be.empty;
  });

  it('calls a model unpriced only while it has no price', async () => {
    entries = [
      {
        ...row,
        id: 'old-gap',
        name: 'Priced since',
        price: 'override',
        unpriced: 4,
        cost_withheld: false,
        needs_price: false,
        cost: null,
        known_cost: 2,
        health: 'Healthy',
      },
      {
        ...row,
        id: 'free',
        name: 'Recorded at zero',
        unpriced: 0,
        cost_withheld: false,
        needs_price: true,
        cost: 0,
      },
    ] as Partial<ModelRow>[];
    totals = { cost: null, known_cost: 2, cost_withheld: false };
    pageFacts = { cost_withheld: false };
    const directory = await fixture<LitElement>(
      html`<model-directory></model-directory>`
    );
    const list = () =>
      directory.shadowRoot!.querySelector('console-windowed-list')?.shadowRoot;
    await waitUntil(() => list()?.querySelector('explained-value'));
    const chips = [...list()!.querySelectorAll('sl-badge')].map((chip) =>
      chip.textContent!.trim()
    );
    expect(chips).to.deep.equal(['Healthy', 'Unpriced']);
    const reasons = [...list()!.querySelectorAll('explained-value')].map(
      (item) => item.value + ' ' + item.reason
    );
    expect(reasons).to.deep.equal([
      '$2.00+ Some requests had no price, so the cost is at least this much.',
      '$0.00 No price is set. The requests were recorded at $0.',
    ]);
  });

  it('never states a cost of zero for covered use', async () => {
    const cost = { cost: 0, cost_withheld: false };
    entries = [
      { ...row, ...cost, zero_cost: 'covered' },
      { ...row, ...cost, id: 'many', alias: 'many', zero_cost: 'unclear' },
      { ...row, ...cost, id: 'free', needs_price: true, zero_cost: null },
    ] as Partial<ModelRow>[];
    totals = { ...cost, prior_cost: 0, zero_cost: 'covered' };
    pageFacts = { cost_withheld: false };
    const directory = await fixture<LitElement>(
      html`<model-directory></model-directory>`
    );
    const list = () =>
      directory.shadowRoot!.querySelector('console-windowed-list')?.shadowRoot;
    await waitUntil(() => list()?.querySelector('explained-value'));
    const values = [...list()!.querySelectorAll('explained-value')].map(
      (item) => item.value
    );
    expect(values).to.deep.equal(['Covered by subscription', '$0.00']);
    const link = [...list()!.querySelectorAll('a')].find(
      (a) => a.textContent === 'Not shown here'
    )!;
    const target = new URL(link.href);
    expect(target.pathname).to.equal('/console/spend');
    expect(target.searchParams.get('model')).to.equal('many');
    expect(content(list()!.host)).not.to.include('$');
    const figures = () =>
      directory.shadowRoot!.querySelector('.figures')?.textContent ?? '';
    await waitUntil(() => figures().includes('Covered by subscription'));
    expect(figures()).not.to.include('$');
    totals = { ...totals, zero_cost: 'unclear' };
    [...directory.shadowRoot!.querySelectorAll('button')]
      .find((button) => button.textContent?.trim() === 'Refresh')!
      .click();
    await waitUntil(() => figures().includes('Cost not shown here'));
    expect(figures()).not.to.include('$');
  });

  it('shows the account figures and says once why a cost is missing', async () => {
    entries = [
      { ...row, cost: null, known_cost: 16.78, cost_withheld: false },
      { ...row, id: 'second', name: 'Second model', cost: null },
      { ...row, id: 'third', name: 'Third model', cost: null },
    ];
    totals = {
      health: { Pending: 109, Failing: 2 },
      requests: 7,
      cost: null,
      known_cost: 16.78,
      cost_withheld: false,
      unpriced_use: 6,
    };
    pageFacts = { cost_withheld: false };
    const directory = await fixture<LitElement>(
      html`<model-directory></model-directory>`
    );
    await waitUntil(() => content(directory).includes('$16.78 est. or more'));
    // The models Spend names have a price now, so they are a figure of their own.
    expect(
      directory
        .shadowRoot!.querySelector('[data-unpriced-use]')!
        .textContent!.replace(/\s+/g, ' ')
        .trim()
    ).to.equal('6 had requests without a price');
    const figures = directory
      .shadowRoot!.querySelector('.figures')!
      .textContent!.replace(/\s+/g, ' ');
    for (const words of ['120 configured', '2 failing', '1 without a price'])
      expect(figures).to.contain(words);
    // One way to filter by price: the figure itself.
    expect(
      [...directory.shadowRoot!.querySelectorAll('button')].filter((b) =>
        /unpriced|without a price/i.test(b.textContent!)
      )
    ).to.have.length(1);
    // The value says why it is not the whole cost, without a legend.
    expect(content(directory)).not.to.contain('+ means');
    const list = directory.shadowRoot!.querySelector('console-windowed-list')!;
    const why = [...list.shadowRoot!.querySelectorAll('explained-value')].map(
      (value) => value.shadowRoot!.querySelector('button')!
    );
    expect(why[0]!.getAttribute('aria-label')).to.contain('at least this much');
    expect(why[1]!.getAttribute('aria-label')).to.contain('No cost is known');
    why[0]!.focus();
    const tooltip = why[0]!.closest('sl-tooltip')!;
    await waitUntil(() => tooltip.open, 'the reason opens on focus');
    const cells = [
      ...list.shadowRoot!.querySelectorAll('tr.data td:last-child'),
    ].map((cell) => cell.textContent!.trim());
    expect(cells.join(' ')).not.to.contain('Unknown');
  });

  it('counts answered failures apart and offers no answer again', async () => {
    entries = [
      {
        ...row,
        health: 'Acknowledged',
        failures: 2,
        alias_failures: [
          {
            alias: row.alias,
            last_failure_at: '2026-12-16T12:00:00Z',
            failed_requests: 2,
            failed_requests_since: null,
          },
        ],
      },
    ];
    totals = { health: { Acknowledged: 1, Failing: 3 } };
    const directory = await fixture<LitElement>(
      html`<model-directory></model-directory>`
    );
    const figures = () =>
      directory
        .shadowRoot!.querySelector('.figures')!
        .textContent!.replace(/\s+/g, ' ');
    await waitUntil(() => figures().includes('1 acknowledged'));
    expect(figures()).to.contain('3 failing');
    await waitUntil(() => content(directory).includes('Acknowledged'));
    expect(content(directory)).not.to.contain('Dismiss the failure alert');
  });

  it('keeps the rows on screen while a filter is read', async () => {
    const directory = await fixture<LitElement>(
      html`<model-directory></model-directory>`
    );
    const inner = directory as unknown as {
      change(key: string, value: string): void;
      pager: { ready: boolean; partial: boolean; rows: { name: string }[] };
    };
    await waitUntil(() => inner.pager?.ready && !inner.pager.partial);
    await directory.updateComplete;
    inner.change('health', 'Failing');
    await directory.updateComplete;
    const list = () =>
      directory.shadowRoot!.querySelector('console-windowed-list')!;
    expect(inner.pager.ready).to.equal(false);
    expect(list().getAttribute('aria-busy')).to.equal('true');
    expect(list().rows).to.have.length(1);
    await waitUntil(() => inner.pager.ready);
    await directory.updateComplete;
    expect(list().getAttribute('aria-busy')).to.equal('false');
  });

  it('knows a missing price was already dismissed', async () => {
    alertRead = (path) =>
      path.includes('/attention/dismissals')
        ? new Response(
            JSON.stringify({
              items: [
                {
                  item_id: 'model-unpriced:' + row.alias,
                  fingerprint: 'unpriced:' + row.alias,
                  reason: 'expected',
                  created_at: '2026-12-16T12:00:00Z',
                  expires_at: null,
                },
              ],
            }),
            { headers: { 'Content-Type': 'application/json' } }
          )
        : undefined;
    const { details } = await expandModel();
    await waitUntil(() =>
      details.innerText.includes('Unpriced requests marked expected')
    );
    expect(details.innerText).not.to.contain('Dismiss the missing price');
  });

  it('dismisses a failure alert from the list, and says so on the row', async () => {
    const failedAt = '2026-12-16T12:00:00Z';
    entries = [
      {
        ...row,
        unpriced: 0,
        price: 'catalog',
        health: 'Failing',
        failures: 3,
        alias_failures: [
          {
            alias: row.alias,
            last_failure_at: failedAt,
            failed_requests: 3,
            failed_requests_since: null,
          },
        ],
      } as Partial<ModelRow>,
    ];
    let stored: Payload[] = [];
    alertRead = (path) =>
      path.includes('/attention/dismissals') && !writes.length
        ? undefined
        : path.includes('/attention/dismissals')
          ? new Response(JSON.stringify({ items: stored }), {
              headers: { 'Content-Type': 'application/json' },
            })
          : undefined;
    session(['view_ai_models']);
    const reader = await expandModel();
    expect(reader.details.innerText).to.contain('3 of 1 request failed');
    expect(reader.details.innerText).not.to.contain('Dismiss the failure');
    reader.directory.remove();
    session();
    const { directory, details } = await expandModel();
    const list = directory.shadowRoot!.querySelector('console-windowed-list')!;
    await waitUntil(() => details.innerText.includes('Dismiss the failure'));
    stored = [
      {
        item_id: 'model:' + row.alias,
        fingerprint: 'last:' + failedAt,
        reason: 'fixed',
        created_at: failedAt,
        expires_at: null,
      },
    ];
    [...details.querySelectorAll<HTMLElement>('sl-button')]
      .find((b) => b.textContent!.trim() === 'Fixed')!
      .click();
    await waitUntil(() => writes.length === 1);
    expect(writes[0]!.path).to.contain('/attention/dismissals');
    expect(writes[0]!.data).to.deep.include({
      fingerprint: 'last:' + failedAt,
      reason: 'fixed',
    });
    await waitUntil(() =>
      list.shadowRoot!.querySelector('[data-testid="dismissed"]')
    );
    expect(content(list)).to.contain('Marked fixed');
  });

  it('keeps bulk deletion behind a single review of the affected account models', async () => {
    entries = [
      row,
      { ...row, name: 'Second model', id: 'second' },
      { ...row, id: 'shared', ownership: 'Shared', name: 'Shared model' },
    ];
    const directory = await fixture<LitElement>(
      html`<model-directory></model-directory>`
    );
    await waitUntil(() => content(directory).includes('111 of 120'));
    const list = await rows(directory);
    // No mode to enter first, and only the account's own rows can be picked.
    expect(picks(list).map((box) => box.getAttribute('label'))).to.deep.equal([
      'Select Review model',
      'Select Second model',
    ]);
    const bar =
      directory.shadowRoot!.querySelector<LitElement>('list-bulk-bar')!;
    const swap = directory.shadowRoot!.querySelector('list-bar-swap')!;
    const place = () => {
      const { top, height } = list.getBoundingClientRect();
      return [
        top,
        height,
        ...[...list.shadowRoot!.querySelectorAll('tr.data')].map(
          (tr) => tr.getBoundingClientRect().height
        ),
      ];
    };
    const before = place();
    expect(swap.hasAttribute('selecting')).to.equal(false);
    await pick(list, 'model');
    await directory.updateComplete;
    await bar.updateComplete;
    expect(swap.hasAttribute('selecting')).to.equal(true);
    expect(bar.shadowRoot!.textContent).to.contain('1 selected');
    expect(place()).to.deep.equal(before);
    button(bar, 'Select loaded (2)').click();
    await directory.updateComplete;
    await bar.updateComplete;
    expect(bar.shadowRoot!.textContent).to.contain('2 selected');
    button(bar, 'Clear').click();
    await directory.updateComplete;
    expect(swap.hasAttribute('selecting')).to.equal(false);
    await pick(list, 'model');
    await pick(list, 'second');
    await directory.updateComplete;
    await bar.updateComplete;
    const actions =
      bar.shadowRoot!.querySelector<LitElement>('resource-actions')!;
    await actions.updateComplete;
    button(actions, 'Review deletion (2)').click();
    const question = await answerConfirmDialog(false);
    expect(question).to.contain('Delete models?');
    expect(question).to.contain('Second model');
    expect(question).to.contain(row.name);
    expect(question).not.to.contain('Shared model');
    expect(writes).to.be.empty;
  });

  it('offers no checkbox without the permission to delete, nor inside a provider', async () => {
    session(['view_ai_models', 'edit_ai_models']);
    const reader = await fixture(html`<model-directory></model-directory>`);
    await waitUntil(() => content(reader).includes('111 of 120'));
    expect(picks(await rows(reader))).to.be.empty;
    expect(reader.shadowRoot!.querySelector('list-bulk-bar')).to.equal(null);
    session();
    const nested = await fixture(
      html`<model-directory
        nested
        .connection=${'connection'}
      ></model-directory>`
    );
    expect(picks(await rows(nested))).to.be.empty;
  });

  it('marks the default with a chip and selects in cards as in the list', async () => {
    entries = [
      { ...row, default: true },
      { ...row, id: 'built-in', name: 'Built-in model', ownership: 'Built-in' },
    ];
    const directory = await fixture<LitElement>(
      html`<model-directory></model-directory>`
    );
    await waitUntil(() => content(directory).includes('111 of 120'));
    const list = await rows(directory);
    const check = (): void => {
      const root = list.shadowRoot!;
      const chips = [...root.querySelectorAll('sl-badge')].filter(
        (chip) => chip.textContent!.trim() === 'Default'
      );
      expect(chips).to.have.lengthOf(1);
      expect(chips[0].getAttribute('variant')).to.equal('success');
      const link = root.querySelector('[data-id="model"] a')!;
      expect(link.textContent!.trim()).to.equal('Review model');
      expect(link.getAttribute('aria-label')).to.equal(
        'Review model · Default'
      );
      expect(picks(list)).to.have.lengthOf(1);
    };
    check();
    const toggle = (label: string) =>
      [...directory.shadowRoot!.querySelectorAll('button')]
        .find((b) => b.textContent!.trim() === label)!
        .click();
    toggle('Cards view');
    await directory.updateComplete;
    await list.updateComplete;
    check();
    await pick(list, 'model');
    await directory.updateComplete;
    expect(
      directory
        .shadowRoot!.querySelector('list-bar-swap')!
        .hasAttribute('selecting')
    ).to.equal(true);
    button(list, 'Remove default');
    toggle('List view');
    await directory.updateComplete;
  });

  describe('removing the default', () => {
    const builtIn = {
      id: 'built-in',
      name: 'Hosted model',
      model_kind: 'llm',
      is_built_in: true,
      is_default: false,
    };
    beforeEach(() => {
      entries = [{ ...row, default: true }];
      stored = { is_default: true };
    });
    async function review(): Promise<LitElement> {
      const directory = await fixture<LitElement>(
        html`<model-directory></model-directory>`
      );
      await waitUntil(() => content(directory).includes('111 of 120'));
      const list = await rows(directory);
      list
        .shadowRoot!.querySelector<HTMLElement>('button[aria-expanded]')!
        .click();
      await list.updateComplete;
      button(list, 'Remove default').click();
      await waitUntil(() => content(directory).includes('Nightly triage'));
      return directory;
    }
    const confirm = (directory: LitElement) =>
      directory
        .shadowRoot!.querySelector<HTMLElement>(
          'sl-dialog sl-button[variant="primary"]'
        )!
        .click();

    it('names the followers and the built-in model, confirms from the server and undoes', async () => {
      catalogue = [builtIn];
      const directory = await review();
      expect(content(directory)).to.contain(
        'If the deployment’s default is its built-in model Hosted model, they use that next. Otherwise nothing is the default until you choose one.'
      );
      expect(writes).to.be.empty;
      catalogue = [{ ...builtIn, is_default: true }];
      confirm(directory);
      await waitUntil(() =>
        content(directory).includes('Hosted model is used instead.')
      );
      expect(writes).to.deep.equal([
        {
          path: '/api/v1/ai-models/model?model_only=true',
          data: { is_default: false, expected_default_model_id: 'model' },
        },
      ]);
      await directory.updateComplete;
      button(directory, 'Undo').click();
      await waitUntil(() =>
        content(directory).includes('Review model is the default again.')
      );
      expect(writes[1].data).to.deep.equal({
        is_default: true,
        expected_default_model_id: null,
      });
      expect(content(directory)).not.to.contain('Undo');
    });

    it('says nothing is the default without a built-in model, and never undoes over a newer choice', async () => {
      const directory = await review();
      expect(content(directory)).to.contain(
        'Nothing is the default until you choose one.'
      );
      confirm(directory);
      await waitUntil(() =>
        content(directory).includes('is no longer the default.')
      );
      catalogue = [
        {
          id: 'other',
          name: 'Newer model',
          model_kind: 'llm',
          is_default: true,
        },
      ];
      defaultChanged = true;
      await directory.updateComplete;
      button(directory, 'Undo').click();
      await waitUntil(() =>
        content(directory).includes(
          'Newer model was made the default meanwhile'
        )
      );
      // The server refused it. Nothing is sent again without the condition.
      expect(writes).to.have.lengthOf(2);
      expect(writes[1].data).to.have.property(
        'expected_default_model_id',
        null
      );
      expect(stored.is_default).to.equal(false);
    });

    it('does not name a newer default the person cannot see', async () => {
      const directory = await review();
      confirm(directory);
      await waitUntil(() =>
        content(directory).includes('is no longer the default.')
      );
      defaultChanged = true;
      await directory.updateComplete;
      button(directory, 'Undo').click();
      await waitUntil(() =>
        content(directory).includes(
          'Another model was made the default meanwhile. It stays the default.'
        )
      );
    });

    it('says so when the model was not the default any more, without Undo', async () => {
      const directory = await review();
      stored = { is_default: false };
      defaultChanged = true;
      catalogue = [
        {
          id: 'other',
          name: 'Newer model',
          model_kind: 'llm',
          is_default: true,
        },
      ];
      confirm(directory);
      await waitUntil(() =>
        content(directory).includes(
          'Review model was not the default any more. Nothing was changed. Newer model is the default.'
        )
      );
      expect(content(directory)).not.to.contain('Undo');
    });

    it('does not speak of flows for an audio model', () => {
      expect(
        defaultFollowers('stt', { agents: [], flows: [], truncated: false })
      ).to.equal('Audio requests that do not name a model');
      expect(afterRemoval('stt', [])).to.equal(
        'Nothing is the default until you choose one. Without a default, audio requests work only while the account has exactly one model of this kind.'
      );
    });

    it('does not claim a removal the server did not keep', async () => {
      const directory = await review();
      alertRead = (path) =>
        path.endsWith('/ai-models/model')
          ? new Response(JSON.stringify({ ...model, is_default: true }), {
              headers: { 'Content-Type': 'application/json' },
            })
          : undefined;
      confirm(directory);
      await waitUntil(() =>
        content(directory).includes('Could not confirm the change.')
      );
      expect(content(directory)).not.to.contain('no longer the default');
    });

    it('is offered only to people who can edit models', async () => {
      session(['view_ai_models', 'delete_ai_models']);
      const directory = await fixture(
        html`<model-directory></model-directory>`
      );
      await waitUntil(() => content(directory).includes('111 of 120'));
      const list = await rows(directory);
      list
        .shadowRoot!.querySelector<HTMLElement>('button[aria-expanded]')!
        .click();
      await list.updateComplete;
      expect(content(list)).to.contain('Open model');
      expect(content(list)).not.to.contain('Remove default');
    });

    it('is offered on the model page, with the same review', async () => {
      at('/console/models/model');
      const page = await fixture<AIModelDetailView>(
        html`<ai-model-detail-view .modelId=${'model'}></ai-model-detail-view>`
      );
      const item = () =>
        [
          ...page.shadowRoot!.querySelectorAll<HTMLElement>('sl-menu-item'),
        ].find((n) => n.textContent!.trim() === 'Remove default');
      await waitUntil(() => !!item());
      expect(
        page.shadowRoot!.querySelector('view-header sl-badge')!.textContent
      ).to.equal('Default');
      item()!.click();
      const question = await answerConfirmDialog(true);
      expect(question).to.contain('Nightly triage');
      expect(question).to.contain(
        'Nothing is the default until you choose one.'
      );
      await waitUntil(() => !item());
      expect(writes[0].data).to.deep.equal({
        is_default: false,
        expected_default_model_id: 'model',
      });
      const undo = () =>
        document.querySelector<HTMLElement>('[data-toast-action]');
      await waitUntil(() => !!undo());
      undo()!.click();
      await waitUntil(() => !!item());
      await closeToasts();
    });
  });

  it('keeps the card view and a labelled column chooser on Models', async () => {
    const host = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    const directory = host.shadowRoot!.querySelector('model-directory')!;
    await waitUntil(() => content(directory).includes('111 of 120 models'));
    const root = directory.shadowRoot!;
    const columns = root.querySelector('fieldset.columns')!;
    expect(columns.querySelector('legend')!.textContent).to.equal('Columns');
    expect(
      [...columns.querySelectorAll('label')].map((l) => l.textContent!.trim())
    ).to.deep.equal(['Provider', 'Tokens', 'Cost']);
    const toggle = [...root.querySelectorAll('button')].find(
      (b) => b.textContent!.trim() === 'Cards view'
    )!;
    toggle.click();
    await directory.updateComplete;
    expect(
      [...root.querySelectorAll('button')].some(
        (b) => b.textContent!.trim() === 'List view'
      )
    ).to.equal(true);
    toggle.click();
    await directory.updateComplete;
  });
  for (const [width, pane] of [
    [768, 732],
    [820, 724],
    [1199, 1103],
    [1200, 904],
    [1440, 550],
  ]) {
    it(`keeps sign-in and price facts in expanded provider details at ${width}px in a ${pane}px pane`, async () => {
      await setViewport({ width, height: 900 });
      at('/console/models/providers');
      const directory = await fixture(
        html`<model-directory
          style=${'display:block;width:' + pane + 'px'}
        ></model-directory>`
      );
      const table = () =>
        directory.shadowRoot!.querySelector('console-windowed-list')
          ?.shadowRoot;
      const button = () =>
        table()?.querySelector<HTMLButtonElement>('button[aria-expanded]');
      await waitUntil(() => !!button());
      button()!.click();
      await waitUntil(() => !!table()?.querySelector('.details'));
      const details = table()!.querySelector<HTMLElement>('.details')!;
      expect(details.innerText).to.contain('Sign-in · 1 stored credential');
      expect(details.innerText).to.contain('Price source · No price');
    });
  }

  it('counts every set filter on the Filters button, also the one for prices', async () => {
    at('/console/models/providers?unpriced=true&health=Failing');
    const el = await fixture(html`<model-directory></model-directory>`);
    await waitUntil(() => el.shadowRoot!.querySelector('page-filters'));
    expect(el.shadowRoot!.querySelector('page-filters')!.active).to.equal(2);
    // On Models the figure outside the button shows it.
    at('/console/models?unpriced=true&health=Failing');
    const models = await fixture(html`<model-directory></model-directory>`);
    await waitUntil(() => models.shadowRoot!.querySelector('page-filters'));
    expect(models.shadowRoot!.querySelector('page-filters')!.active).to.equal(
      1
    );
  });

  it('expands one provider and checks the selected credential after replacement', async () => {
    at('/console/models/providers');
    const directory = await fixture(html`<model-directory></model-directory>`);
    async function expand(el: Element): Promise<void> {
      const table = el.shadowRoot!.querySelector('console-windowed-list')!;
      const action = () =>
        table.shadowRoot!.querySelector<HTMLButtonElement>(
          'button[aria-expanded]'
        );
      await waitUntil(() => !!action());
      action()!.click();
    }
    await expand(directory);
    const nested = () =>
      directory
        .shadowRoot!.querySelector('console-windowed-list')!
        .shadowRoot!.querySelector('model-directory');
    await waitUntil(() => !!nested());
    await expand(nested()!);
    expect(paths.some((path) => path.includes('connection=connection'))).to.be
      .true;
    await (
      nested()!.shadowRoot!.querySelector('console-windowed-list') as LitElement
    ).updateComplete;
    button(
      nested()!.shadowRoot!.querySelector('console-windowed-list')!,
      'Rotate credential'
    ).click();
    await waitUntil(() => content(nested()!).includes('Visible flows'));
    field(nested()!, 'sl-input', 'synthetic-key');
    button(nested()!, 'Rotate credential').click();
    await waitUntil(() => content(nested()!).includes('Replacement saved'));
    expect(writes.map((r) => r.path)).to.deep.equal([
      '/api/v1/ai-models/model?model_only=true',
    ]);
  });
  it('launches Add directly, reviews a saved connection without a live call and verifies the registration', async () => {
    const host = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    await host.openConsoleForm({
      id: 'model.add',
      signal: new AbortController().signal,
    });
    const directory = host.shadowRoot!.querySelector('model-directory')!;
    const wizard =
      directory.shadowRoot!.querySelector<LitElement>('add-model')!;
    await waitUntil(
      () => !!wizard.shadowRoot!.querySelector('[label="Connection"]')
    );
    field(wizard, '[label="Connection"]', 'model');
    await wizard.updateComplete;
    button(wizard, 'Next').click();
    await wizard.updateComplete;
    field(wizard, '[data-field="model_identifier"]', 'demo');
    button(wizard, 'Review').click();
    await waitUntil(() => content(wizard).includes('Unknown price'));
    expect(content(wizard)).to.include('What this allows');
    expect(writes.map((w) => w.path)).to.deep.equal([
      '/api/v1/ai-models/catalog-price',
    ]);
    button(wizard, 'Add model').click();
    await waitUntil(() =>
      content(wizard).includes('Connection not yet verified')
    );
    expect(writes[1].path).to.equal('/api/v1/ai-models?connection_id=model');
    expect(writes[1].data).not.to.have.property('api_key');
    expect(paths.some((p) => p.includes('completions'))).to.be.false;
  });
  it('returns focus to Add a model, not the body, after Add from the header closes', async () => {
    const host = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    await host.openConsoleForm({
      id: 'model.add',
      signal: new AbortController().signal,
    });
    const directory = host.shadowRoot!.querySelector('model-directory')!;
    const wizard =
      directory.shadowRoot!.querySelector<LitElement>('add-model')!;
    wizard.dispatchEvent(new CustomEvent('close-modal'));
    await waitUntil(() => !directory.shadowRoot!.querySelector('add-model'));
    const active = directory.shadowRoot!.activeElement as HTMLElement | null;
    expect(active?.textContent?.trim()).to.equal('Add a model');
    expect(document.activeElement === document.body).to.equal(false);
  });
  it('opens pricing=edit, converts rates, preserves zero and previews the exact historical window before failure', async () => {
    at('/console/models/model?pricing=edit');
    const view = await fixture(
      html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
    );
    await waitUntil(
      () => !!view.shadowRoot!.querySelector('[data-testid=price-form]')
    );
    expect(content(view)).not.to.include('Fetch from provider');
    field(view, '[data-testid=price-output]', '2.5');
    field(view, '[data-testid=price-request]', '0.12');
    field(view, '[data-testid=price-effective-from]', '2026-01-03');
    button(view, 'Save price').click();
    await waitUntil(
      () => !!view.shadowRoot!.querySelector('model-price-history')
    );
    expect(writes[0].data).to.include({
      input_price_per_1k: 0,
      output_price_per_1k: 0.0025,
      request_price: 0.12,
      effective_from: new Date('2026-01-03T00:00:00').toISOString(),
    });
    const history = view.shadowRoot!.querySelector('model-price-history')!;
    button(history, 'Review past usage').click();
    await waitUntil(() => content(history).includes('4 of 7'));
    expect(content(history).replace(/\s+/g, ' ')).to.include('change $1.00');
    button(history, 'Apply to past usage').click();
    await waitUntil(() =>
      content(history).includes('saved price is unchanged')
    );
    expect(writes[2].data).to.deep.equal({
      ...writes[1].data,
      dry_run: false,
      preview_token: 'preview',
    });
    expect(content(view)).to.include('Price saved');
  });
  describe('arrival focus from Set price', () => {
    /** The deepest focused element, through shadow roots. */
    const deepActive = (): Element | null => {
      let active = document.activeElement;
      while (active?.shadowRoot?.activeElement)
        active = active.shadowRoot.activeElement;
      return active;
    };
    const title = (view: Element) =>
      view
        .shadowRoot!.querySelector('view-header')!
        .shadowRoot!.querySelector<HTMLElement>('h1')!;
    const inRate = (view: Element) => {
      const input = view.shadowRoot!.querySelector('[data-testid=price-input]');
      const host = (deepActive()?.getRootNode() as ShadowRoot | null)?.host;
      return Boolean(input && host === input);
    };
    /** What the frame does when the page title announces itself. */
    const frameFocusesTitle = (view: Element) => {
      title(view).tabIndex = -1;
      title(view).focus();
    };
    const mount = () =>
      fixture(
        html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
      );

    it('keeps the first rate when the frame focuses the title after the form', async () => {
      at('/console/models/model?pricing=edit');
      const view = await mount();
      await waitUntil(() => inRate(view), 'first rate not focused');
      frameFocusesTitle(view);
      await waitUntil(() => inRate(view), 'title kept arrival focus');
      expect(writes).to.be.empty;
    });

    it('keeps the first rate when the frame focused the title before the form', async () => {
      let answer: () => void = () => {};
      pricingGate = new Promise((resolve) => (answer = resolve));
      at('/console/models/model?pricing=edit');
      const view = await mount();
      await waitUntil(() => !!view.shadowRoot!.querySelector('view-header'));
      await (view.shadowRoot!.querySelector('view-header') as LitElement)
        .updateComplete;
      frameFocusesTitle(view);
      answer();
      await waitUntil(() => inRate(view), 'first rate not focused');
      expect(writes).to.be.empty;
    });

    it('leaves the title once the person moved there', async () => {
      at('/console/models/model?pricing=edit');
      const view = await mount();
      await waitUntil(() => inRate(view), 'first rate not focused');
      title(view).dispatchEvent(
        new PointerEvent('pointerdown', { bubbles: true, composed: true })
      );
      frameFocusesTitle(view);
      await new Promise((r) => setTimeout(r, 30));
      expect(deepActive() === title(view), 'focus left the title').to.be.true;
    });

    it('does not take a control the person chose while the price loads', async () => {
      let answer: () => void = () => {};
      pricingGate = new Promise((resolve) => (answer = resolve));
      at('/console/models/model?pricing=edit');
      const view = await mount();
      await waitUntil(() => !!crumb(view));
      const back = crumb(view)!;
      back.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Tab', bubbles: true })
      );
      back.focus();
      answer();
      await waitUntil(
        () => !!view.shadowRoot!.querySelector('[data-testid=price-form]')
      );
      await new Promise((r) => setTimeout(r, 30));
      expect(deepActive() === back, 'focus left the chosen link').to.be.true;
      expect(writes).to.be.empty;
    });
  });

  it('guards editing and uses the review aggregate independently of recent requests', async () => {
    priceEnabled = false;
    session(['view_ai_models', 'view_flows']);
    at('/console/models/model?pricing=edit');
    const view = await fixture(
      html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
    );
    await waitUntil(() => content(view).includes('price overrides'));
    expect(view.shadowRoot!.querySelector('[data-testid=price-form]')).to.be
      .null;
    at('/console/models/model?tab=usage');
    const usage = await fixture(
      html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
    );
    await waitUntil(() => content(usage).includes('2 review runs'));
    expect(content(usage)).to.include('Estimated cost per review');
    expect(paths.some((path) => path.includes('/interactions'))).to.be.false;
  });
  it('returns to the same failed case or provider filter and rejects unrelated destinations', async () => {
    const target = '/console/runs/run?tab=events#request';
    at('/console/models/providers?back=' + encodeURIComponent(target));
    const directory = await fixture(html`<model-directory></model-directory>`);
    expect(crumb(directory)?.getAttribute('href')).to.equal(target);
    const providers = '/console/models/providers?health=Failing#connection';
    at('/console/models/model?back=' + encodeURIComponent(providers));
    const view = await fixture(
      html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
    );
    await waitUntil(() => crumb(view)?.textContent?.trim() === 'Providers');
    expect(crumb(view)?.getAttribute('href')).to.equal(providers);
    const finding = '/console/reports/weekly-review/findings/finding-1';
    at(
      '/console/models/model?pricing=edit&back=' + encodeURIComponent(finding)
    );
    expect(returnToCase()).to.equal(finding);
    for (const invalid of [
      'https://example.com/console/runs/run',
      '/console/settings',
      '/console/../outside',
    ]) {
      at('/console/models?back=' + encodeURIComponent(invalid));
      expect(returnToCase()).to.be.null;
    }
  });
  it('does not restore earlier model activity pages or counts', async () => {
    const query = {
      resource: 'model.activity',
      filters: { model: 'model', kind: 'runtime-sessions' },
      range: 'last-30',
    };
    await cache.read({ ...query, cursor: null }, async () => ({
      items: [{ id: 'previous' }],
      nextCursor: null,
    })).refresh;
    await cache.read(
      { ...query, resource: 'model.activity.count' },
      async () => ({
        matched: 42,
        total: 42,
      })
    ).refresh;
    const activity = new ModelActivity(
      cache,
      'model',
      true,
      query.range,
      {},
      '',
      () => {}
    );
    try {
      expect(activity.pager.rows).to.be.empty;
      expect(activity.pager.count).to.be.undefined;
      await waitUntil(
        () => activity.pager.count?.total === 1 && activity.pager.ready
      );
      expect(activity.pager.rows.map((row) => row.id)).to.deep.equal([
        'session',
      ]);
      cache.dispose();
      expect(activity.pager.rows).to.be.empty;
      expect(activity.pager.count).to.be.undefined;
    } finally {
      activity.disconnect();
    }
  });

  it('uses the reported session title, a dedicated count and a window action', async () => {
    at('/console/models/model?tab=activity');
    const view = await fixture(
      html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
    );
    const table = () => view.shadowRoot!.querySelector('console-windowed-list');
    await waitUntil(
      () => !!table() && content(table()!).includes('Checks · Review')
    );
    expect(content(table()!)).to.include('Open in window');
    expect(
      paths.some((p) => p.includes('runtime-sessions') && p.includes('limit=0'))
    ).to.be.true;
  });
  it('recomputes percentage after Back, reviews the stop and verifies the returned budget', async () => {
    at('/console/spend/budgets?dialog=set');
    const host = await fixture<LitElement>(
      html`<budget-policy-editor .page=${true}></budget-policy-editor>`
    );
    const el = host.shadowRoot!.querySelector<LitElement>('budgets-view')!;
    const limit = (amount: string) => {
      const field =
        el.shadowRoot!.querySelector<HTMLInputElement>('input[type=number]')!;
      field.value = amount;
      field.dispatchEvent(new Event('input'));
    };
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[aria-label="Warning unit"]')
    );
    const unit = el.shadowRoot!.querySelector<HTMLSelectElement>(
      '[aria-label="Warning unit"]'
    )!;
    unit.value = 'percent';
    unit.dispatchEvent(new Event('change'));
    limit('0');
    await el.updateComplete;
    button(el, 'Review').click();
    await el.updateComplete;
    expect(content(el)).to.include('positive hard limit');
    limit('100');
    button(el, 'Review').click();
    await waitUntil(() => content(el).includes('What this allows'));
    expect(content(el)).to.include('$80');
    button(el, 'Back').click();
    await el.updateComplete;
    limit('200');
    button(el, 'Review').click();
    await waitUntil(() => content(el).includes('What this allows'));
    expect(content(el)).to.include('$160');
    expect(
      writes.every((w) => w.path.endsWith('/budget/review') && !w.data.token)
    ).to.be.true;
    button(el, 'Set a budget').click();
    await waitUntil(() => content(el).includes('Budget saved and verified.'));
    expect(writes.filter((w) => w.data.token)).to.have.length(1);
    expect(writes.at(-1)!.data).to.include({
      soft_limit_usd: 160,
      hard_limit_usd: 200,
      token: 'review',
    });
    expect(content(el)).to.include('No confirmed crossing');
  });
  it('respects denied direct entry and looks up the exact policy from Inbox', async () => {
    session(['view_cost']);
    at('/console/spend/budgets?policy=budget&dialog=set');
    const el = await fixture(
      html`<budget-policy-editor .page=${true}></budget-policy-editor>`
    );
    await waitUntil(() => paths.some((p) => p.includes('policy=budget')));
    const nested = el.shadowRoot!.querySelector('budgets-view')!;
    await waitUntil(() => content(nested).includes('Delivery'));
    expect(content(nested)).to.include('You cannot save');
    expect(content(nested)).not.to.include('Edit budget');
    expect(writes).to.be.empty;
    expect(el.shadowRoot!.querySelector('[data-console-form]')).to.be.null;
  });
});

describe('provider rows', () => {
  const base = {
    credentials: 'Stored',
    configured: 1,
    ownership: 'Account',
  } as ModelRow;
  const row = (id: string, extra: Partial<ModelRow> = {}): ModelRow => ({
    ...base,
    id,
    name: 'Example AI',
    ...extra,
  });

  it('tells same-named connections apart', () => {
    const a = row('a');
    const b = row('b');
    const shared = row('c', { ownership: 'Shared' });
    const rows = [a, b, shared];
    expect(providerName(a, rows)).to.equal('Example AI');
    expect(providerName(b, rows)).to.equal('Example AI · connection 2');
    expect(providerName(shared, rows)).to.equal('Example AI · Shared');
    expect(providerName(a, [a])).to.equal('Example AI');
  });

  it('tells same-named connections apart by how they are reached', () => {
    const a = row('a', { route: 'Provider address' });
    const b = row('b', { route: 'Custom address' });
    const rows = [a, b];
    expect(providerName(a, rows)).to.equal('Example AI · Provider address');
    expect(providerName(b, rows)).to.equal('Example AI · Custom address');
  });

  it('says how many credentials are stored in words', () => {
    expect(signInFact(row('a'))).to.equal('1 stored credential');
    expect(signInFact(row('a', { credentials: 'Repair' }))).to.equal(
      'Failed · 1 stored credential'
    );
    expect(signInFact(row('a', { configured: 2 }))).to.equal(
      '2 stored credentials'
    );
    expect(
      signInFact(row('a', { credentials: 'Mixed', configured: 1 }))
    ).to.equal('Mixed · 1 stored credential');
    expect(
      signInFact(row('a', { credentials: 'Missing', configured: 0 }))
    ).to.equal('Missing');
  });
});
