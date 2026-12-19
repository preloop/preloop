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
  let entries: Partial<ModelRow>[];
  let totals: Payload;
  let pageFacts: Payload;
  let countGate: Promise<void> | undefined;
  let refuseCostSort: boolean;
  let connectionVeto: boolean;
  let paths: string[];
  let writes: { path: string; data: Payload }[];
  let priceEnabled: boolean;
  let failed: boolean;
  let impactFailed: boolean;
  let detached: boolean;
  let replaced: boolean;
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
    paths = [];
    writes = [];
    priceEnabled = true;
    failed = false;
    impactFailed = false;
    detached = false;
    replaced = false;
    pricingGate = null;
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
        if (init?.method === 'PUT') replaced = true;
        return json({
          ...model,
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
              flows: [],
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
      await waitUntil(() => requests().length === 2);
      expect(requests().map((p) => p.has('count_only'))).to.have.members([
        false,
        true,
      ]);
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
    for (const action of [
      'Select models',
      'Select loaded',
      'Review deletion (2)',
    ]) {
      const trigger = [
        ...directory.shadowRoot!.querySelectorAll('button'),
      ].find((b) => b.textContent!.trim() === action)!;
      trigger.click();
      await directory.updateComplete;
    }
    const question = await answerConfirmDialog(false);
    expect(question).to.contain('Delete models?');
    expect(question).to.contain('Second model');
    expect(question).to.contain(row.name);
    expect(question).not.to.contain('Shared model');
    expect(writes).to.be.empty;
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
      await waitUntil(
        () => !!view.shadowRoot!.querySelector('view-header a[slot=top]')
      );
      const back = view.shadowRoot!.querySelector<HTMLElement>(
        'view-header a[slot=top]'
      )!;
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
