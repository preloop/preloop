import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import { ConsoleReadCache } from '../console-read-cache';
import { router } from '../router';
import { currentConsoleSession, setConsoleSession } from '../console-session';
import {
  updateConsolePreferences,
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import {
  initialUnit,
  rowShown,
  type BriefingSections,
  type BriefingUpdate,
} from './briefing-sections';
import './briefing-sections';
import { trendSegments } from './briefing-trend';

const at = new Date(Date.now() - 60_000).toISOString();

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function section(name: string, extra: Record<string, unknown> = {}) {
  const base = {
    section: name,
    scope: 's'.repeat(64),
    range: '30d',
    since: at,
    until: at,
    prior_since: at,
    prior_until: at,
    as_of: at,
    buckets: [at, at, at],
    visible: true,
    unit: 'calls',
    headline: 3,
    prior: null,
    series: [1, null, 3],
    coverage: {},
    details: {},
    items: [],
    next_cursor: null,
  };
  const details: Record<string, unknown> = {
    usage: {
      current: {
        requests: 10,
        failed: 0,
        unpriced: 0,
        missing_tokens: 0,
        input: 10,
        output: 10,
        cache_read: 0,
        cache_creation: 0,
        reasoning: 0,
        tokens: 2000,
        dollars: 12.5,
      },
      budgets: [],
      can_manage: true,
      can_set_prices: true,
    },
    activity: { counts: { calls: 3, errors: 0, work: 0, total: 3 } },
    delivery: { counts: { review: 3 }, per_output_usd: null },
    compliance: { partial: false, checked: ['redactions'] },
    gateway: {
      planes: {
        model: {
          served: true,
          requests: 3,
          failed: 0,
          endpoints: ['/openai/v1'],
          docs: '/guide/ai-proxy',
        },
      },
      active_keys: 1,
      manage_keys: '/console/settings/api-keys',
    },
    inventory: { counts: { agents: 2 }, first: 'agents', sorts: {} },
  };
  return {
    ...base,
    unit: name === 'usage' ? 'dollars' : base.unit,
    details: details[name] ?? {},
    items:
      name === 'compliance'
        ? [
            {
              id: 'redactions',
              scope: 'period',
              value: 0,
              state: 'measured',
              target: 'redaction_applied',
            },
          ]
        : [],
    ...extra,
  };
}

describe('Home Briefing sections', () => {
  let answers: Record<string, () => Response>;
  let fetch: sinon.SinonStub;
  let patches: Record<string, unknown>[];
  let refusePatch: boolean | number;

  const session = (permissions: string[] | null = null) =>
    setConsoleSession({
      enabled: true,
      permissions,
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });

  const mount = async (range = '30d'): Promise<BriefingSections> => {
    const el = await fixture<BriefingSections>(
      html`<briefing-sections .range=${range}></briefing-sections>`
    );
    await waitUntil(
      () => !el.shadowRoot!.querySelector('[aria-busy="true"]'),
      'sections settle'
    );
    return el;
  };

  const rows = (el: BriefingSections) =>
    [...el.shadowRoot!.querySelectorAll<HTMLElement>('ul.rows > li')].map(
      (li) => li.dataset.section
    );

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    setNewConsoleForTest(true);
    session();
    patches = [];
    refusePatch = false;
    answers = {};
    for (const name of [
      'usage',
      'activity',
      'delivery',
      'compliance',
      'gateway',
      'inventory',
    ])
      answers[name] = () => json(section(name));
    fetch = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/me') && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body));
        patches.push(body);
        if (refusePatch === true || refusePatch === patches.length)
          return json({}, 500);
        return json({
          scope: 'test',
          revision: 'r2',
          impersonating: false,
          new_console: true,
          revealed: [],
          show_everything: false,
          sections: body.sections ?? {},
          home_tab: null,
          usage_unit: body.usage_unit ?? null,
        });
      }
      const name = url.pathname.split('/console/briefing/')[1];
      if (name && answers[name]) {
        const response = answers[name]();
        if (!response.ok) return response;
        return json({
          ...(await response.json()),
          range: url.searchParams.get('range'),
        });
      }
      return json({});
    });
  });

  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('shows request-only Activity without adding traffic to Connections', async () => {
    answers.activity = () =>
      json(section('activity', { visible: false, details: {} }));
    const el = await mount();
    const root = el.shadowRoot!;
    expect(
      root.querySelector('[data-section=activity] .figure')?.textContent
    ).to.contain('3 requests');
    expect(
      root.querySelector('[data-section=gateway] .name')?.textContent
    ).to.equal('Connections');
    expect(
      root.querySelector('[data-section=gateway] .figure')?.textContent
    ).to.contain('1 active key');
    expect(root.querySelector('[data-section=gateway] svg.trend')).not.to.exist;
  });

  it('keeps gateway results out of Activity after a scope change', async () => {
    answers.gateway = () => json(section('gateway', { scope: 'x'.repeat(64) }));
    const el = await mount();
    expect(el.shadowRoot!.querySelector('briefing-activity')?.gateway).to.equal(
      undefined
    );
  });

  it('marks a row that needs a person, keeps the order and acts in place', async () => {
    answers.usage = () =>
      json(
        section('usage', {
          coverage: { unpriced: 4400 },
          details: {
            can_set_prices: true,
            current: {
              requests: 9000,
              failed: 0,
              unpriced: 4400,
              missing_tokens: 0,
              input: 10,
              output: 10,
              cache_read: 0,
              cache_creation: 0,
              reasoning: 0,
              tokens: 2000,
              dollars: 12.5,
            },
            budgets: [],
            can_manage: true,
          },
        })
      );
    answers.gateway = () =>
      json(
        section('gateway', {
          details: {
            planes: {
              model: {
                served: true,
                requests: 100,
                failed: 60,
                failures: [
                  {
                    status_code: 403,
                    count: 60,
                    cause: 'refused',
                    sampled: 50,
                    at,
                    callers: [
                      {
                        type: 'agent',
                        id: 'a',
                        name: 'Support agent',
                        count: 50,
                      },
                    ],
                  },
                ],
                endpoints: ['/openai/v1'],
                docs: '/guide/ai-proxy',
              },
            },
          },
        })
      );
    const el = await mount();
    const row = (id: string) =>
      el.shadowRoot!.querySelector(`li[data-section="${id}"]`)!;
    const button = (id: string) => row(id).querySelector('sl-button');
    // The chevron closes every row in one column, button or not.
    const edges = [
      ...el.shadowRoot!.querySelectorAll<HTMLElement>('.chevron'),
    ].map((c) => c.getBoundingClientRect().right);
    expect(edges.length).to.equal(rows(el).length);
    expect(new Set(edges).size).to.equal(1);
    for (const line of el.shadowRoot!.querySelectorAll('.line'))
      expect(line.lastElementChild!.className).to.equal('chevron');
    expect(rows(el)).to.deep.equal([
      'usage',
      'activity',
      'delivery',
      'compliance',
      'gateway',
      'inventory',
    ]);
    expect(row('usage').querySelector('.sentence')!.textContent).to.contain(
      '4.4K requests have no price, so spend reads low.'
    );
    expect(button('usage')!.textContent!.trim()).to.equal('Set prices');
    expect(button('usage')!.getAttribute('href')).to.equal(
      '/console/spend/pricing?show=missing'
    );
    expect(Boolean(row('usage').querySelector('.mark'))).to.equal(true);
    // A healthy row says so and offers nothing to do.
    expect(
      row('compliance').querySelector('.sentence')!.textContent!.trim()
    ).to.equal('The 1 check is clear.');
    expect(Boolean(button('compliance'))).to.equal(false);
    expect(Boolean(row('compliance').querySelector('.mark'))).to.equal(false);
    // See cause opens the row where it stands, for this visit only.
    const figures = row('activity').querySelector('.figure')!.textContent!;
    expect(figures).to.include('3 calls');
    expect(figures).to.include('100 model requests');
    expect(
      row('activity')
        .querySelector('.sentence')!
        .textContent!.match(/60 requests failed/g)
    ).to.have.length(1);
    expect(button('gateway')).not.to.exist;
    button('activity')!.click();
    await waitUntil(
      () =>
        row('activity')
          .querySelector('briefing-activity')
          ?.shadowRoot?.querySelector('briefing-gateway')?.shadowRoot
          ?.activeElement?.id === 'causes'
    );
    expect(patches).to.deep.equal([]);
  });

  it('hides Set prices from a person who may not set one', async () => {
    session(['view_cost']);
    answers.usage = () =>
      json(
        section('usage', {
          coverage: { unpriced: 3 },
          details: {
            current: { requests: 10, dollars: 2, tokens: 9 },
            can_set_prices: false,
          },
        })
      );
    const el = await mount();
    const usage = el.shadowRoot!.querySelector('li[data-section="usage"]')!;
    expect(usage.querySelector('.sentence')!.textContent).to.contain(
      '3 requests have no price'
    );
    // The page still names the models, so the way there stays.
    const offer = usage.querySelector('sl-button')!;
    expect(offer.textContent!.trim()).to.equal('See models');
    expect(offer.getAttribute('href')).to.equal(
      '/console/spend/pricing?show=missing'
    );
  });

  it('opens both unit costs and the covered count on Delivery', async () => {
    answers.delivery = () =>
      json(
        section('delivery', {
          headline: 84,
          details: {
            counts: { pull_request: 84 },
            per_pull_request_usd: 1.84,
            per_review_usd: 0.06,
            counted: 78,
            merged: 84,
            can_view_report: true,
          },
        })
      );
    const el = await mount();
    const row = el.shadowRoot!.querySelector('[data-section=delivery]')!;
    row.querySelector('button')!.click();
    await waitUntil(() => !!row.querySelector('briefing-delivery'));
    expect(row.textContent).to.contain(
      'Pull requests cost $1.84 est. each, reviews $0.06.'
    );
    const body = row.querySelector('briefing-delivery')!.shadowRoot!;
    expect(body.textContent).to.contain('Counted in the figure');
    expect(
      [...body.querySelectorAll('.bar .end a')].map((a) =>
        a.getAttribute('href')
      )
    ).to.deep.equal(['/console/reports/delivery']);
  });

  it('opens a filtered Delivery visit without saving any disclosure or Usage changes', async () => {
    const pinned = {
      list: 'briefing',
      tab: 'delivery',
      filters: { options: { kind: 'review', range: '7d' } },
    };
    const el = await fixture<BriefingSections>(
      html`<briefing-sections .pinned=${pinned} range="7d"></briefing-sections>`
    );
    await waitUntil(() =>
      fetch.getCalls().some((c) => String(c.args[0]).includes('kind=review'))
    );
    const summary = el.shadowRoot!.querySelector(
      '[data-section=delivery] .head'
    );
    expect(summary?.getAttribute('aria-expanded')).to.equal('true');
    expect(el.shadowRoot!.activeElement).to.equal(summary);
    expect(patches).to.be.empty;
  });

  it('keeps an empty pinned Delivery hidden without report access', async () => {
    session([]);
    answers.delivery = () =>
      json(section('delivery', { visible: false, details: {} }));
    const pinned = {
      list: 'briefing',
      tab: 'delivery',
      filters: { options: { kind: 'review' } },
    };
    const el = await fixture<BriefingSections>(
      html`<briefing-sections .pinned=${pinned}></briefing-sections>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('.notice'));
    expect(rows(el)).not.to.include('delivery');
    expect(patches).to.be.empty;
  });

  it('shows the six rows in fixed order, each with one header and no second amber area', async () => {
    const el = await mount();
    expect(rows(el)).to.deep.equal([
      'usage',
      'activity',
      'delivery',
      'compliance',
      'gateway',
      'inventory',
    ]);
    for (const li of el.shadowRoot!.querySelectorAll('ul.rows > li'))
      expect(li.querySelectorAll('button.head')).to.have.length(1);
    // Home has no primary action in its sections.
    expect(
      el.shadowRoot!.querySelector('sl-button[variant="primary"]')
    ).to.equal(null);
    expect(el.shadowRoot!.innerHTML).not.to.contain('warning-500');
  });

  it('reads each section independently with the shared range and the saved unit', async () => {
    await mount('7d');
    const urls = fetch.args
      .map(([input]) => new URL(String(input), location.origin))
      .filter((u) => u.pathname.includes('/console/briefing/'));
    expect(urls).to.have.length(6);
    for (const url of urls)
      expect(url.searchParams.get('range')).to.equal('7d');
    const usage = urls.find((u) => u.pathname.endsWith('/usage'))!;
    expect(usage.searchParams.get('unit')).to.equal('dollars');
  });

  it('opens Usage and Activity at first and leaves the rest closed', async () => {
    const el = await mount();
    const expanded = [
      ...el.shadowRoot!.querySelectorAll<HTMLElement>('button.head'),
    ].map((b) => b.getAttribute('aria-expanded'));
    expect(expanded).to.deep.equal([
      'true',
      'true',
      'false',
      'false',
      'false',
      'false',
    ]);
    expect(el.shadowRoot!.querySelector('briefing-usage')).to.exist;
    expect(el.shadowRoot!.querySelector('briefing-activity')).to.exist;
    expect(el.shadowRoot!.querySelector('briefing-delivery')).to.equal(null);
  });

  it('gives open Usage, Activity and Compliance room and leaves Delivery as it was', async () => {
    answers.delivery = () =>
      json(section('delivery', { headline: 2, series: [1, 1, 1] }));
    const el = await mount();
    const root = el.shadowRoot!;
    for (const id of ['compliance', 'delivery']) {
      root
        .querySelector<HTMLButtonElement>(
          `li[data-section="${id}"] button.head`
        )!
        .click();
    }
    await el.updateComplete;
    const body = (id: string) =>
      root.querySelector<HTMLElement>(`li[data-section="${id}"] .body`)!;
    const space = (token: string) => {
      const probe = document.createElement('div');
      probe.style.paddingTop = `var(${token})`;
      document.body.append(probe);
      const px = parseFloat(getComputedStyle(probe).paddingTop);
      probe.remove();
      return px;
    };
    const small = space('--sl-spacing-small');
    const large = space('--sl-spacing-large');
    expect(small).to.be.greaterThan(0);
    for (const id of ['usage', 'activity', 'compliance']) {
      const style = getComputedStyle(body(id));
      expect(parseFloat(style.paddingTop), id).to.equal(small);
      expect(parseFloat(style.paddingBottom), id).to.equal(large);
    }
    const delivery = getComputedStyle(body('delivery'));
    expect(parseFloat(delivery.paddingTop)).to.equal(0);
    expect(body('delivery').classList.contains('roomy')).to.be.false;
  });

  it('keeps a refused change for this visit only, including through a range change', async () => {
    const el = await mount();
    const delivery = () =>
      el.shadowRoot!.querySelector<HTMLButtonElement>(
        'li[data-section="delivery"] button.head'
      )!;
    const top = el.shadowRoot!.querySelector<HTMLElement>(
      'li[data-section="usage"]'
    )!.offsetTop;
    delivery().click();
    await el.updateComplete;
    // Feedback is immediate; nothing above the opened row moves.
    expect(delivery().getAttribute('aria-expanded')).to.equal('true');
    expect(
      el.shadowRoot!.querySelector<HTMLElement>('li[data-section="usage"]')!
        .offsetTop
    ).to.equal(top);
    await waitUntil(() => patches.length === 1);
    expect(patches[0].sections).to.deep.equal({ delivery: true });
    refusePatch = true;
    el.shadowRoot!.querySelector<HTMLButtonElement>(
      'li[data-section="gateway"] button.head'
    )!.click();
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('.notice')
        ?.textContent?.includes('Could not remember Connections')
    );
    expect(
      el
        .shadowRoot!.querySelector('li[data-section="gateway"] button.head')!
        .getAttribute('aria-expanded')
    ).to.equal('true');
    el.range = '7d';
    await el.updateComplete;
    await waitUntil(() => !!el.shadowRoot!.querySelector('briefing-gateway'));
    const usage = el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-section=usage] button.head'
    )!;
    usage.click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('.notice')?.textContent?.includes('Usage')
    );
    expect(usage.ariaExpanded).to.equal('false');
    expect(el.shadowRoot!.querySelector('briefing-gateway')).to.exist;
    el.remove();
    const next = await mount();
    expect(next.shadowRoot!.querySelector('briefing-gateway')).to.equal(null);
    expect(next.shadowRoot!.querySelector('briefing-usage')).to.exist;
  });

  it('keeps refused rows through unrelated updates and follows confirmed choices', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    const head = root.querySelector<HTMLButtonElement>(
      '[data-section=compliance] button.head'
    )!;
    refusePatch = true;
    head.click();
    await waitUntil(
      () => !!root.querySelector('[data-section=compliance] [role=status]')
    );
    refusePatch = false;
    await updateConsolePreferences({ usage_unit: 'tokens' });
    expect(head.ariaExpanded).to.equal('true');
    head.click();
    await waitUntil(() => patches.length === 3);
    await updateConsolePreferences({ sections: { compliance: true } });
    await el.updateComplete;
    expect(head.ariaExpanded).to.equal('true');
    expect(patches.map((p) => Object.keys(p).sort())).to.deep.equal([
      ['revision', 'sections'],
      ['revision', 'usage_unit'],
      ['revision', 'sections'],
      ['revision', 'sections'],
    ]);
    setConsoleSession(null);
    await el.updateComplete;
    expect(rows(el)).to.deep.equal([]);
    expect(root.textContent).not.to.include('Could not remember');
  });

  it('omits a section without authorized evidence', async () => {
    answers.compliance = () => json(section('compliance', { visible: false }));
    const el = await mount();
    expect(rows(el)).not.to.include('compliance');
  });

  it('fails one row alone and retries only that row', async () => {
    answers.gateway = () => json({}, 500);
    const el = await mount();
    const row = el.shadowRoot!.querySelector('li[data-section="gateway"]')!;
    expect(row.textContent).to.contain('This section could not load.');
    expect(rows(el)).to.have.length(6);
    const before = fetch.callCount;
    answers.gateway = () => json(section('gateway'));
    row.querySelector<HTMLButtonElement>('button')!.click();
    await waitUntil(
      () =>
        !!el.shadowRoot!.querySelector('li[data-section="gateway"] button.head')
    );
    const after = fetch.args
      .slice(before)
      .map(([input]) => String(input))
      .filter((u) => u.includes('/console/briefing/'));
    expect(after).to.have.length(1);
    expect(after[0]).to.contain('/gateway');
  });

  it('hides an empty Delivery unless the person may manage it', async () => {
    answers.delivery = () =>
      json(section('delivery', { visible: false, headline: 0 }));
    expect(
      rowShown(
        'delivery',
        section('delivery', { visible: false }) as never,
        'ready',
        false
      )
    ).to.equal(false);
    expect(
      rowShown(
        'delivery',
        section('delivery', { visible: false }) as never,
        'ready',
        true
      )
    ).to.equal(true);
    session(['view_flows']);
    const el = await mount();
    expect(rows(el)).not.to.include('delivery');
  });

  it('opens the account definition independently of report scheduling', async () => {
    answers.delivery = () =>
      json(
        section('delivery', {
          visible: false,
          headline: 0,
          details: { can_manage: true, revision: 0 },
        })
      );
    const el = await mount();
    const link = el.shadowRoot!.querySelector('a[href="/console/delivery"]');
    // Its name and sentence share the columns of the rows around it.
    const starts = (id: string) =>
      ['.name', '.sentence'].map((part) =>
        Math.round(
          el
            .shadowRoot!.querySelector(`[data-section="${id}"] ${part}`)!
            .getBoundingClientRect().left
        )
      );
    for (const width of ['1100px', '700px']) {
      el.style.width = width;
      expect(starts('delivery'), width).to.deep.equal(starts('compliance'));
    }
    el.style.width = '358px';
    const sentence = el.shadowRoot!.querySelector('.manage .sentence')!;
    expect(sentence.textContent).to.contain('No merges or closed issues');
    expect(sentence.getBoundingClientRect().right).to.be.lessThan(
      link!.getBoundingClientRect().left
    );
    expect(link?.textContent?.trim()).to.equal('Manage delivery');
    expect(
      fetch
        .getCalls()
        .some(
          (call) =>
            String(call.args[0]).includes('/delivery?') &&
            String(call.args[0]).includes('measure=definition')
        )
    ).to.be.true;
  });

  it('reports the last read time and hides itself when nothing is shown', async () => {
    const updates: BriefingUpdate[] = [];
    for (const name of Object.keys(answers))
      answers[name] = () => json(section(name, { visible: false }));
    session(['view_flows']);
    const el = await fixture<BriefingSections>(
      html`<briefing-sections
        @briefing-updated=${(e: CustomEvent<BriefingUpdate>) =>
          updates.push(e.detail)}
      ></briefing-sections>`
    );
    await waitUntil(() => updates.some((u) => u.settled));
    const last = updates[updates.length - 1];
    expect(last).to.deep.equal({ asOf: at, settled: true, shown: 0 });
    await el.updateComplete;
    expect(el.hidden).to.equal(true);
  });

  it('shares one passive minute across focus, visibility and the timer', async () => {
    const clock = sinon.useFakeTimers({
      now: Date.now(),
      shouldClearNativeTimers: true,
      toFake: [
        'Date',
        'setTimeout',
        'clearTimeout',
        'setInterval',
        'clearInterval',
      ],
    });
    let hidden = false;
    sinon.stub(document, 'hidden').get(() => hidden);
    const visibility = () =>
      document.dispatchEvent(new Event('visibilitychange'));
    const focus = () => window.dispatchEvent(new Event('focus'));
    const reads = () =>
      fetch.args.filter(([u]) => String(u).includes('/console/briefing/'))
        .length;
    try {
      const el = await fixture<BriefingSections>(
        html`<briefing-sections></briefing-sections>`
      );
      await clock.tickAsync(0);
      expect(reads()).to.equal(6);
      focus();
      visibility();
      await clock.tickAsync(59_999);
      expect(reads()).to.equal(6);
      await clock.tickAsync(1);
      expect(reads()).to.equal(12);
      hidden = true;
      visibility();
      await clock.tickAsync(85_000);
      focus();
      expect(reads()).to.equal(12);
      hidden = false;
      visibility();
      focus();
      await clock.tickAsync(0);
      expect(reads()).to.equal(18);
      await clock.tickAsync(59_999);
      expect(reads()).to.equal(18);
      await clock.tickAsync(1);
      expect(reads()).to.equal(24);
      el.remove();
      visibility();
      focus();
      await clock.tickAsync(60_000);
      expect(reads()).to.equal(24);
    } finally {
      clock.restore();
    }
  });

  it('recovers failed or invalidated sections immediately and stops on scope changes', async () => {
    answers.usage = () => json({}, 503);
    const el = await mount();
    answers.usage = () => json(section('usage'));
    const calls = sinon.spy(el, 'load');
    window.dispatchEvent(new Event('focus'));
    expect(calls.args).to.deep.equal([['usage']]);
    await calls.firstCall.returnValue;
    calls.resetHistory();
    invalidateApiCaches();
    window.dispatchEvent(new Event('focus'));
    expect(calls.callCount).to.equal(6);
    await Promise.all(calls.returnValues);
    calls.resetHistory();
    session([]);
    window.dispatchEvent(new Event('focus'));
    document.dispatchEvent(new Event('visibilitychange'));
    await el.updateComplete;
    expect(calls.called).to.be.false;
    expect(rows(el)).to.deep.equal([]);
  });

  it('rechecks a revoked section during the passive minute and withdraws its scope', async () => {
    const el = await mount();
    const cache = currentConsoleSession()!.cache;
    cache.invalidate('console.briefing.activity');
    answers.activity = () => json({}, 403);
    const calls = sinon.spy(el, 'load');
    window.dispatchEvent(new Event('focus'));
    expect(calls.args).to.deep.equal([['activity']]);
    await calls.firstCall.returnValue;
    await el.updateComplete;
    expect(cache.disposed).to.be.true;
    expect(rows(el)).to.deep.equal([]);
  });

  it('keeps in-flight sections on a background refresh', async () => {
    const el = await mount();
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    fetch.callsFake(async () => {
      await held;
      return json(section('usage'));
    });
    const load = el.load('usage');
    const pending = el['pending'].get('usage')!;
    try {
      el['refresh']();
      expect(pending.signal.aborted).to.equal(false);
    } finally {
      release();
      await load;
    }
  });

  it('paints a cached answer at once on return, then refreshes behind it', async () => {
    await mount();
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    for (const name of Object.keys(answers)) {
      const answer = answers[name];
      answers[name] = () => answer();
    }
    fetch.callsFake(async (input) => {
      await held;
      const name = new URL(String(input), location.origin).pathname.split(
        '/console/briefing/'
      )[1];
      return answers[name]?.() ?? json({});
    });
    const again = await fixture<BriefingSections>(
      html`<briefing-sections></briefing-sections>`
    );
    // No reserved rows: every row came from the cache.
    expect(again.shadowRoot!.querySelectorAll('.reserved')).to.have.length(0);
    expect(rows(again)).to.have.length(6);
    release();
  });

  it('defaults to estimated dollars, keeps an explicit legacy choice, and never overrides a saved one', () => {
    expect(initialUnit(null)).to.equal('dollars');
    localStorage.setItem('overview_usage_unit', 'tokens');
    expect(initialUnit(null)).to.equal('tokens');
    expect(initialUnit('dollars')).to.equal('dollars');
  });

  it('uses the latest confirmed unit when another save wins during a refusal', async () => {
    const el = await mount();
    const usage = el.shadowRoot!.querySelector('briefing-usage')!;
    const select =
      usage.shadowRoot!.querySelector<HTMLSelectElement>('select')!;
    refusePatch = 2;
    const concurrent = updateConsolePreferences({ usage_unit: 'tokens' });
    select.value = 'tokens';
    select.dispatchEvent(new Event('change'));
    await concurrent;
    await waitUntil(() => !!el.shadowRoot!.querySelector('.notice'));
    expect(select.value).to.equal('tokens');
  });

  it('keeps the last toggle through a queued save and refusal', async () => {
    const el = await mount();
    const head = el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-section=compliance] button.head'
    )!;
    refusePatch = 2;
    head.click();
    head.click();
    await waitUntil(() => !!el.shadowRoot!.querySelector('.notice'));
    expect(head.ariaExpanded).to.equal('false');
    expect(patches.map((p) => p.sections)).to.deep.equal([
      { compliance: true },
      { compliance: false },
    ]);
  });

  it('changes the unit at once, saves it, and restores it on refusal', async () => {
    const el = await mount();
    const usage = el.shadowRoot!.querySelector('briefing-usage')!;
    await usage.updateComplete;
    const select = usage.shadowRoot!.querySelector<HTMLSelectElement>(
      'select[aria-label="Unit"]'
    )!;
    select.value = 'tokens';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => patches.some((p) => p.usage_unit === 'tokens'));
    await waitUntil(() =>
      fetch.args.some(([u]) => String(u).includes('unit=tokens'))
    );
    refusePatch = true;
    select.value = 'dollars';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('.notice')
        ?.textContent?.includes('Could not save the unit')
    );
    expect((usage as unknown as { unit: string }).unit).to.equal('tokens');
  });

  it('breaks the trend at missing buckets and reserves the line with no history', async () => {
    expect(trendSegments([1, 2, null, 3, 4])).to.have.length(2);
    expect(trendSegments([1, null, 3])).to.have.length(0);
    expect(trendSegments([5])).to.have.length(0);
    answers.inventory = () => json(section('inventory', { series: undefined }));
    const el = await mount();
    const row = el.shadowRoot!.querySelector('li[data-section="inventory"]')!;
    // Beside a large number the words read as a contradiction: leave it empty.
    const trend = row.querySelector('.trend')!;
    expect(trend.textContent!.trim()).to.equal('');
    expect(trend.getAttribute('aria-label')).to.equal('Count: no history yet');
  });

  it('re-reads every row when the range changes', async () => {
    const el = await mount();
    const before = fetch.callCount;
    el.range = '24h';
    await waitUntil(
      () =>
        fetch.args
          .slice(before)
          .filter(([u]) => String(u).includes('range=24h')).length === 6
    );
  });

  it('rejects stale range data on a failed new read and labels a failed refresh', async () => {
    const el = await mount();
    answers.usage = () => json({}, 503);
    await el.load('usage');
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('briefing-usage')).to.exist;
    expect(el.shadowRoot!.textContent).to.contain('Retry Usage');
    el.range = '24h';
    await el.updateComplete;
    await waitUntil(() => el.shadowRoot!.textContent!.includes('Retry Usage'));
    expect(el.shadowRoot!.querySelector('briefing-usage')).to.equal(null);
    expect(el.shadowRoot!.textContent).to.contain('Retry Usage');
  });
  it('removes all scoped data when the session is disposed', async () => {
    const el = await mount();
    setConsoleSession(null);
    await el.updateComplete;
    expect(rows(el)).to.deep.equal([]);
  });
  it('does not retain an earlier membership after a section refusal', async () => {
    const el = await mount();
    answers.activity = () => json({}, 403);
    await el.load('activity');
    await el.updateComplete;
    expect(rows(el)).to.have.length(0);
    expect(el.shadowRoot!.textContent).not.to.include('$12.50');
  });
  it('warms a disclosed local destination on keyboard intent without navigating', async () => {
    const el = await mount();
    const load = sinon.stub().resolves();
    const action = sinon.stub();
    const match = sinon
      .stub(router, 'match')
      .returns({ chain: [{ path: 'spend', load, action }], params: {} });
    el.shadowRoot!.querySelector('briefing-usage')!
      .shadowRoot!.querySelector<HTMLAnchorElement>('a[href="/console/spend"]')!
      .focus();
    expect(match.calledWith('/console/spend')).to.equal(true);
    expect(load.called).to.equal(true);
    expect(action.called).to.equal(false);
  });

  it('marks isolated observations without drawing a line across missing buckets', async () => {
    answers.usage = () => json(section('usage', { series: [0, null, 2] }));
    const el = await mount();
    const row = el.shadowRoot!.querySelector('li[data-section="usage"]')!;
    const graph = row.querySelector('briefing-usage')!.shadowRoot!;
    expect(row.querySelectorAll('svg circle')).to.have.length(2);
    expect(row.querySelector('svg polyline')).to.equal(null);
    expect(graph.querySelectorAll('figure rect')).to.have.length(2);
  });
});
