import { setViewport } from '@web/test-runner-commands';
import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import '../../setup-tests';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { returnToCase, type ModelRow } from './model-data';
import { providerName, signInFact } from './model-providers';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import './settings/ai-models-view';
import './settings/ai-model-detail-view';
import '../../components/budget-policy-editor';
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
const at = (path: string) => history.replaceState(null, '', path);

describe('Scoped model directory and budgets', () => {
  let original: string;
  let cache: ConsoleReadCache;
  let paths: string[];
  let writes: { path: string; data: Payload }[];
  let priceEnabled: boolean;
  let failed: boolean;
  let replaced: boolean;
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
    paths = [];
    writes = [];
    priceEnabled = true;
    failed = false;
    replaced = false;
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const path = url.pathname;
      paths.push(path + url.search);
      const params = url.searchParams;
      const data = typeof init?.body === 'string' ? JSON.parse(init.body) : {};
      if (init?.method && init.method !== 'GET')
        writes.push({ path: path + url.search, data });
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (path.endsWith('/me')) return json(profile);
      if (path.endsWith('/features'))
        return json({ features: { model_price_overrides: priceEnabled } });
      if (path.endsWith('/ai-models/directory')) {
        if (failed) return json({}, 503);
        if (params.get('count_only'))
          return json({
            total: 120,
            matched: 111,
            health: { Pending: 111 },
            providers: ['Custom'],
            cost: null,
            unpriced: 1,
          });
        return json({ items: [row], next_cursor: null });
      }
      if (path.endsWith('/catalog-price'))
        return json({ source: 'none', price: {} });
      if (path.endsWith('/ai-models')) return json(model);
      if (path.endsWith('/ai-models/model')) {
        if (init?.method === 'PUT') replaced = true;
        return json({
          ...model,
          credentials_secret_id: replaced ? 'replacement' : 'previous',
        });
      }
      if (path.endsWith('/pricing'))
        return json({
          source: 'model_config',
          price: { input_per_1m: 0, output_per_1m: 3 },
          currency: 'USD',
          model_alias: row.alias,
          fetch_supported: false,
        });
      if (path.endsWith('/summary')) return json(summary);
      if (path.endsWith('/used-by')) return json({ agents: [], flows: [] });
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
      if (path.endsWith('/reprice'))
        return data.dry_run
          ? json({
              dry_run: true,
              rows_examined: 7,
              rows_updated: 4,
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
    at(original);
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
  });
  it('counts independently, keeps last rows during refresh and erases them on a scope change', async () => {
    const host = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    const directory = host.shadowRoot!.querySelector('model-directory')!;
    await waitUntil(() => content(directory).includes('111 of 120 models'));
    expect(
      paths.filter((path) => path.includes('/directory?')).length
    ).to.equal(2);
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
    expect(
      directory.shadowRoot!.querySelector('a[slot=top]')?.getAttribute('href')
    ).to.equal(target);
    const providers = '/console/models/providers?health=Failing#connection';
    at('/console/models/model?back=' + encodeURIComponent(providers));
    const view = await fixture(
      html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
    );
    await waitUntil(() => content(view).includes('Back to providers'));
    expect(
      view.shadowRoot!.querySelector('a[slot=top]')?.getAttribute('href')
    ).to.equal(providers);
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
