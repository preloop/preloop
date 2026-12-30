import { expect, fixture, html, oneEvent } from '@open-wc/testing';
import sinon from 'sinon';
import type {
  BriefingSection,
  GatewayDetails,
  UsageDetails,
} from '../console-briefing-api';
import type { BriefingGateway, BriefingUsage } from './briefing-traffic';
import './briefing-traffic';

const at = '2026-12-16T00:00:00Z';
const base = {
  section: 'x',
  scope: 's'.repeat(64),
  range: '30d' as const,
  since: at,
  until: at,
  prior_since: at,
  prior_until: at,
  as_of: at,
  buckets: [],
  visible: true,
  prior: null,
  coverage: {},
  items: [],
  next_cursor: null,
};

const facts = {
  requests: 26300,
  failed: 41,
  unpriced: 0,
  missing_tokens: 0,
  input: 36_100_000,
  output: 12_100_000,
  cache_read: 0,
  cache_creation: 0,
  reasoning: 0,
  tokens: 48_200_000,
  dollars: 1284,
};

function usage(
  details: UsageDetails,
  extra: Partial<BriefingSection<UsageDetails>> = {}
): BriefingSection<UsageDetails> {
  return { ...base, unit: 'dollars', headline: 1284, details, ...extra };
}

describe('Home Usage and Gateway bodies', () => {
  afterEach(() => sinon.restore());

  it('offers $ est. first and Tokens second and asks the host to save a change', async () => {
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage .data=${usage({ current: facts })}></briefing-usage>`
    );
    expect(
      el.shadowRoot!.querySelector('.grid > :first-child')!.textContent
    ).to.contain('No account limit.');
    expect(
      el.shadowRoot!.querySelector('.grid > :last-child')!.textContent
    ).not.to.contain('No account limit.');
    const select = el.shadowRoot!.querySelector<HTMLSelectElement>(
      'select[aria-label="Unit"]'
    )!;
    expect([...select.options].map((o) => o.textContent!.trim())).to.deep.equal(
      ['$ est.', 'Tokens']
    );
    select.value = 'tokens';
    setTimeout(() => select.dispatchEvent(new Event('change')));
    const event = (await oneEvent(el, 'unit-change')) as CustomEvent;
    expect(event.detail).to.equal('tokens');
  });

  it('draws the unit select with the console border and arrow', async () => {
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage .data=${usage({ current: facts })}></briefing-usage>`
    );
    const style = getComputedStyle(
      el.shadowRoot!.querySelector('select[aria-label="Unit"]')!
    );
    // Not the browser's own box, which stood beside styled selects on Home.
    expect(style.appearance).to.equal('none');
    expect(style.backgroundImage).to.contain('data:image/svg+xml');
    expect(style.paddingRight).to.equal('28px');
    expect(style.fontSize).to.equal('13px');
  });

  it('shows range, requests, token split, tool calls and the change from the prior period', async () => {
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage
        .data=${usage(
          {
            current: facts,
            tool_calls: 13800,
            prior: { ...facts, dollars: 1000, requests: 20000 },
          },
          { prior: 1000 }
        )}
      ></briefing-usage>`
    );
    const text = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('30d · 26.3K requests');
    expect(text).to.contain('36.1M input');
    expect(text).to.contain('12.1M output');
    expect(text).to.contain('13.8K tool calls');
    expect(text).to.contain('+28% vs the previous 30d');
    expect(text).to.contain('Previous 30d: $1,000.00 est.');
  });

  it('measures This month against the monthly limit and the same part of last month', async () => {
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage
        .data=${usage(
          {
            current: facts,
            prior: { ...facts, dollars: 1000, requests: 20000 },
            budgets: [
              {
                id: 'b',
                subject_id: null,
                period: 'monthly',
                start: at,
                end: at,
                soft: 1500,
                hard: 2000,
                spend: 1284,
                forecast: null,
                matches_range: true,
              },
            ],
          },
          { range: 'this-month', prior: 1000 }
        )}
      ></briefing-usage>`
    );
    const text = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('this month · 26.3K requests');
    expect(text).to.contain('+28% vs the same part of last month');
    expect(text).to.contain('Same part of last month: $1,000.00 est.');
    expect(text).to.contain('Monthly limit');
    expect(text).not.to.contain('compared separately');
  });

  it('labels a calendar budget separately from the range and shows a forecast only when given', async () => {
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage
        .data=${usage({
          current: facts,
          can_manage: false,
          budgets: [
            {
              id: 'b',
              subject_id: null,
              period: 'monthly',
              start: at,
              end: at,
              soft: 1500,
              hard: 2000,
              spend: 1284,
              forecast: null,
              matches_range: false,
            },
          ],
        })}
      ></briefing-usage>`
    );
    const text = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Monthly limit');
    expect(text).to.contain('soft $1,500.00 · hard $2,000.00');
    expect(text).to.contain('compared separately from the 30d range');
    expect(text).not.to.contain('Forecast');
    // Without manage_budgets there is no Configure limits.
    expect(text).not.to.contain('Configure limits');
  });

  it('keeps both periods, measured zeros and links in sparse Usage', async () => {
    const budget = {
      id: 'b',
      subject_id: null,
      period: 'daily',
      start: at,
      end: at,
      soft: 0,
      hard: 40,
      spend: null,
      forecast: null,
      matches_range: false,
    };
    const monthly = { ...budget, id: 'm', period: 'monthly', hard: 600 };
    const current = { ...facts, input: 0, reasoning: null, failed: 0 };
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage
        .data=${usage(
          {
            current,
            budgets: [budget, monthly],
            tool_calls: 0,
            scoped_budgets: 2,
          },
          { series: [0, null, 2, null, 3, 0] }
        )}
      ></briefing-usage>`
    );
    const root = el.shadowRoot!;
    const text = () => root.textContent!.replace(/\s+/g, ' ');
    expect(root.querySelectorAll('figure rect')).to.have.length(4);
    expect(text().match(/compared separately/g)).to.have.length(1);
    expect(text().match(/Spend not recorded yet/g)).to.have.length(1);
    for (const word of [
      'Daily limit',
      'Monthly limit',
      'soft $0.00',
      'hard $600.00',
      '0 input',
      '0 tool calls',
      '0 failed',
      '2 scoped budgets',
    ])
      expect(text()).to.include(word);
    expect(text()).not.to.include('reasoning');
    expect(
      [...root.querySelectorAll('a')].map((a) => a.textContent!.trim())
    ).to.deep.equal(['Open Spend']);
    expect(root.querySelector('a[href="/console/spend"]')).to.exist;
    el.data = usage(
      {
        current,
        budgets: [{ ...budget, spend: 0, matches_range: true }, monthly],
      },
      { series: [0, 0, null, 0, 0, 0] }
    );
    await el.updateComplete;
    expect(root.querySelectorAll('figure rect')).to.have.length(5);
    const budgetRows = root.querySelectorAll('ul.budgets > li');
    expect(budgetRows[0].textContent).to.include('$0.00 est. spent');
    expect(budgetRows[1].textContent).to.include('Spend not recorded yet');
    expect(text()).to.match(/Monthly.+compared separately/);
  });

  it('groups the token split as separate facts with room under the bar', async () => {
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage
        .data=${usage({ current: facts, tool_calls: 13800 })}
      ></briefing-usage>`
    );
    const list = el.shadowRoot!.querySelector('ul.line')!;
    const facts_ = [...list.querySelectorAll('li')].map((li) =>
      li.textContent!.replace(/\s+/g, ' ').trim()
    );
    expect(facts_).to.include.members([
      '36.1M input',
      '12.1M output',
      '41 failed',
      '13.8K tool calls',
    ]);
    // No dotted run: each fact is its own item, none carries a separator.
    expect(list.textContent).not.to.contain('·');
    expect(list.getAttribute('aria-label')).to.equal('Usage facts');
  });

  it('leaves unpriced requests to the row, unless a reached limit took its place', async () => {
    const data = (spend: number) =>
      usage(
        {
          current: { ...facts, dollars: null, unpriced: 7 },
          can_manage: true,
          budgets: [
            {
              id: 'monthly',
              period: 'monthly',
              soft: null,
              hard: 100,
              spend,
              unpriced: 7,
            },
          ],
        },
        { coverage: { unpriced: 7 } }
      );
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage .data=${data(10)}></briefing-usage>`
    );
    const said = '7 requests without a price';
    expect(el.shadowRoot!.textContent).not.to.contain(said);
    el.data = data(100);
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.contain(said);
    const configure = [...el.shadowRoot!.querySelectorAll('button')].find((b) =>
      b.textContent!.includes('Configure limits')
    )!;
    setTimeout(() => configure.click());
    await oneEvent(el, 'configure-limits');
  });

  const gateway = (
    details: GatewayDetails
  ): BriefingSection<GatewayDetails> => ({
    ...base,
    unit: 'requests',
    headline: 3,
    details,
  });

  it('lists why requests failed, with the callers and the fix', async () => {
    const el = await fixture<BriefingGateway>(
      html`<briefing-gateway
        traffic
        .data=${gateway({
          planes: {
            model: {
              served: true,
              requests: 100,
              failed: 12,
              failures: [
                {
                  status_code: 403,
                  count: 9,
                  cause: 'model_not_allowed',
                  model: 'large-model',
                  sampled: 9,
                  at: base.as_of,
                  callers: [
                    { type: 'agent', id: 'a', name: 'Support agent', count: 9 },
                  ],
                },
              ],
              endpoints: ['/openai/v1'],
              docs: '/guide/ai-proxy',
            },
          },
        })}
      ></briefing-gateway>`
    );
    const causes = el.shadowRoot!.querySelector('.causes')!;
    const text = causes.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('403, access was refused · 9 requests');
    expect(text).to.contain('large-model is not on the list of models');
    expect(text).to.contain('3 requests failed for other reasons.');
    expect(causes.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/inbox?kind=failures'
    );
    await el.showCauses();
    expect(el.shadowRoot!.activeElement?.id).to.equal('causes');
  });

  it('says an outage is over and offers no fix for it', async () => {
    const failure = (over: boolean) => ({
      status_code: 503,
      count: 9,
      cause: 'provider_down',
      model: 'large-model',
      sampled: 9,
      at: base.as_of,
      callers: [],
      over,
    });
    const show = (failures: object[]) =>
      fixture<BriefingGateway>(
        html`<briefing-gateway
          traffic
          .data=${gateway({
            planes: {
              model: {
                served: true,
                requests: 20,
                failed: 9,
                failures,
                endpoints: ['/openai/v1'],
                docs: '/guide/ai-proxy',
              },
            },
          } as never)}
        ></briefing-gateway>`
      );
    let causes = (await show([failure(true)])).shadowRoot!.querySelector(
      '.causes'
    )!;
    expect(causes.textContent).to.contain('This is over.');
    expect(causes.querySelector('a')!.textContent).to.equal(
      'Open failed requests'
    );
    // The list covers the period the number on Home covers.
    expect(causes.querySelector('a')!.getAttribute('href')).to.equal(
      `/console/spend/gateway?result=failed&range=${gateway({}).range}`
    );
    causes = (
      await show([failure(true), failure(false)])
    ).shadowRoot!.querySelector('.causes')!;
    expect(causes.querySelector('a')!.textContent).to.equal('Fix in Inbox');
  });

  it('shows both planes with endpoint, copy, format, docs and Manage keys, and never a key value', async () => {
    const write = sinon.stub().resolves();
    sinon.stub(navigator, 'clipboard').value({ writeText: write });
    const el = await fixture<BriefingGateway>(
      html`<briefing-gateway
        .data=${gateway({
          planes: {
            model: {
              served: true,
              requests: 3,
              failed: 1,
              rate_limited: 1,
              endpoints: ['/openai/v1', '/anthropic/v1', '/google/v1'],
              docs: '/guide/ai-proxy',
            },
            tool: {
              served: false,
              requests: 0,
              failed: 0,
              endpoints: ['/mcp'],
              docs: '/guide/mcp-server',
            },
          },
          active_keys: 2,
          manage_keys: '/console/settings/api-keys',
        })}
      ></briefing-gateway>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('[data-plane="model"]')!.textContent).to.contain(
      'Served'
    );
    expect(root.querySelector('[data-plane="tool"]')!.textContent).to.contain(
      'Idle'
    );
    const format = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Model API format"]'
    )!;
    format.value = '/anthropic/v1';
    format.dispatchEvent(new Event('change'));
    await el.updateComplete;
    expect(
      root.querySelector('[data-plane="model"] code')!.textContent
    ).to.contain('/anthropic/v1');
    root
      .querySelector<HTMLButtonElement>('[data-plane="model"] button.quiet')!
      .click();
    expect(write.firstCall.args[0]).to.equal(location.origin + '/anthropic/v1');
    expect(
      root.querySelector('a[href="https://docs.preloop.ai/guide/mcp-server"]')
    ).to.exist;
    expect(
      root.querySelector('a[href="/console/settings/api-keys"]')!.textContent
    ).to.equal('Manage keys');
    expect(root.textContent).to.contain('2 active keys');
    expect(root.textContent).not.to.contain('1 rate-limited request');
    expect(root.textContent).not.to.match(/sk-|key_[a-z0-9]/i);
  });
  it('marks incomplete dollars, keeps unknown gaps and switches units', async () => {
    const current = {
      ...facts,
      unpriced: 4,
      dollars_series: [null, null, null, 3],
      partial_dollars_series: [0, 2, null, null],
      tokens_series: [12, 4, 9, 0],
    };
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage
        .data=${usage({ current }, { coverage: { unpriced: 4 } })}
      ></briefing-usage>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelectorAll('figure rect')).to.have.length(3);
    expect(root.querySelectorAll('rect.partial')).to.have.length(2);
    expect(root.querySelector('rect.partial title')?.textContent).to.include(
      '$0.00'
    );
    expect(root.querySelector('.key')!.textContent!.trim()).to.equal(
      'Outlined: some requests had no price. Blank: no data.'
    );
    el.unit = 'tokens';
    await el.updateComplete;
    expect(root.querySelectorAll('figure rect')).to.have.length(4);
    expect(root.querySelector('rect.partial')).to.equal(null);
    expect(
      root.querySelector('figure svg')?.getAttribute('aria-label')
    ).to.include('Tokens');
  });

  it('does not chart all-unknown prices as zero', async () => {
    const current = { ...facts, dollars: null, dollars_series: [null, null] };
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage .data=${usage({ current })}></briefing-usage>`
    );
    expect(el.shadowRoot!.querySelector('figure')).to.equal(null);
    expect(el.shadowRoot!.textContent).to.include('No prices available');
  });

  it('uses the selected unit series while the unit read is pending', async () => {
    const current = { ...facts, tokens_series: [12, 23, 0, 0, 2] };
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage
        unit="tokens"
        .data=${usage({ current }, { series: [1, 2] })}
      ></briefing-usage>`
    );
    expect(
      el.shadowRoot!.querySelector('figure svg')?.getAttribute('aria-label')
    ).to.include('Tokens');
  });
  it('hides a supplied forecast before a tenth of the finite period or at zero spend', async () => {
    const budget = {
      id: 'b',
      subject_id: null,
      period: 'monthly',
      start: '2026-12-15T00:00:00Z',
      end: '2027-01-15T00:00:00Z',
      soft: 10,
      hard: 20,
      forecast: 19,
      matches_range: false,
      spend: 1,
    };
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage
        .data=${usage({ current: facts, budgets: [budget] })}
      ></briefing-usage>`
    );
    expect(el.shadowRoot!.textContent).not.to.include('Forecast');
    el.data = usage({
      current: facts,
      budgets: [{ ...budget, start: '2026-12-01T00:00:00Z', spend: 0 }],
    });
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).not.to.include('Forecast');
  });
  it('says why a limit counted less than the estimate beside it', async () => {
    const budget = {
      id: 'b',
      subject_id: null,
      period: 'monthly',
      start: '2020-01-01T00:00:00Z',
      end: '2030-01-01T00:00:00Z',
      soft: 10,
      hard: 20,
      forecast: null,
      matches_range: false,
      spend: 0.02,
    };
    const el = await fixture<BriefingUsage>(
      html`<briefing-usage
        .data=${usage({ current: { ...facts, dollars: 40 }, budgets: [budget] })}
      ></briefing-usage>`
    );
    const note = () =>
      el.shadowRoot!.querySelector('[data-testid="budget-counted"]');
    expect(note()!.textContent).to.include('when each request ran');
    el.data = usage({
      current: { ...facts, dollars: 40 },
      budgets: [{ ...budget, spend: 40 }],
    });
    await el.updateComplete;
    expect(note()).to.equal(null);
    // A period that began inside the range is compared over its own days.
    for (const [spend, shown] of [
      [5, true],
      [30, false],
    ] as const) {
      el.data = usage(
        {
          current: { ...facts, dollars: 40, dollars_series: [10, 30] },
          budgets: [{ ...budget, start: '2026-12-01T00:00:00Z', spend }],
        },
        {
          since: '2026-11-30T00:00:00Z',
          buckets: ['2026-11-30T00:00:00Z', '2026-12-01T00:00:00Z'],
        }
      );
      await el.updateComplete;
      expect(!!note()).to.equal(shown);
    }
  });
  it('keeps all observed limits reachable and the copy fallback explicit', async () => {
    const limits = Array.from({ length: 7 }, (_, i) => ({
      provider: 'Example',
      model: 'Model ' + i,
      at,
      requests_limit: 50,
      requests_remaining: 0,
    }));
    const el = await fixture<BriefingGateway>(
      html`<briefing-gateway
        .data=${gateway({ planes: { model: { served: true, requests: 12, failed: 1, endpoints: ['/openai/v1'], docs: '/guide/ai-proxy', limits } } })}
      ></briefing-gateway>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelectorAll('.limits li')).to.have.length(6);
    root.querySelector<HTMLButtonElement>('button[aria-expanded]')!.click();
    await el.updateComplete;
    expect(root.querySelectorAll('.limits li')).to.have.length(7);
    sinon.stub(navigator, 'clipboard').value(undefined);
    root.querySelector<HTMLButtonElement>('button.quiet')!.click();
    await el.updateComplete;
    expect(root.querySelector('[role=alert]')?.textContent).to.include(
      'Could not copy'
    );
  });
});
