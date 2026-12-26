import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { SessionCase } from '../session-reader-api';
import './session-case-blocks';
import { askedByText, type SessionCaseBlocks } from './session-case-blocks';

const ID = '11111111-1111-4111-8111-111111111111';

function evidence(cost: Partial<SessionCase['cost']> = {}): SessionCase {
  return {
    kind: 'session',
    id: ID,
    asked_by: {
      person: 'Jane Doe',
      person_hidden: false,
      connection: null,
      sign_in: null,
      missing: false,
    },
    rules: {
      total: 0,
      pending: 0,
      approved: 0,
      declined: 0,
      other: 0,
      rows: [],
      can_open: true,
      href: null,
    },
    result: {
      state: 'ended',
      ended_at: null,
      stop_reason: null,
      summary: null,
      run_status: 'FAILED',
      run_href: '/console/runs/run-1',
    },
    cost: {
      visible: true,
      estimated_cost: 1.5,
      currency: 'USD',
      requests: 3,
      unpriced_requests: 0,
      metered: true,
      spend_href: null,
      ...cost,
    },
    record: {
      retention_days: 90,
      retention_class: 'evidence',
      can_open: false,
      events: [],
      more: false,
      missing: true,
      href: null,
    },
  };
}

const detail = (extra: Record<string, unknown> = {}) => ({
  session: { id: ID, ...extra },
  usage_by_model: [
    {
      model_alias: 'example-large',
      estimated_cost: 1.25,
      request_count: 2,
      unpriced_request_count: 0,
    },
    {
      model_alias: 'example-small',
      estimated_cost: null,
      request_count: 1,
      unpriced_request_count: 1,
    },
    {
      model_alias: 'example-plan',
      estimated_cost: 0,
      request_count: 3,
      unpriced_request_count: 0,
      subscription_request_count: 3,
    },
  ],
});

describe('session case blocks', () => {
  let read: sinon.SinonStub;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    read = sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(detail())));
  });
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  const mount = (data: SessionCase) =>
    fixture<SessionCaseBlocks>(
      html`<session-case-blocks .data=${data}></session-case-blocks>`
    );
  const models = (el: SessionCaseBlocks) =>
    el.shadowRoot!.querySelector('session-model-spend');
  const open = (el: SessionCaseBlocks) => {
    models(el)!.shadowRoot!.querySelector('details')!.open = true;
  };
  const text = (el: SessionCaseBlocks) =>
    models(el)!.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  it('writes out hidden characters in the name of a held tool', async () => {
    const data = evidence();
    data.rules.total = 1;
    data.rules.rows = [
      {
        tool_name: 'read\u202etxt',
        rule_name: null,
        status: 'pending',
        href: '/console/approval/req-1',
      },
    ] as unknown as SessionCase['rules']['rows'];
    const el = await mount(data);
    const link = el.shadowRoot!.querySelector(
      'a[href="/console/approval/req-1"]'
    )!;
    expect(link.textContent).to.contain('read\\u{202E}txt');
  });

  it('links back to the run that started the session', async () => {
    const el = await mount(evidence());
    const link = el.shadowRoot!.querySelector('a[href="/console/runs/run-1"]')!;
    expect(link.textContent!.trim()).to.equal('Started by a run');
    expect(link.parentElement!.textContent).to.contain('failed');
  });

  it("says apart what Preloop's own requests cost", async () => {
    const el = await mount(evidence({ internal_cost: 0.25 }));
    const said = el
      .shadowRoot!.querySelector('[data-testid="session-internal-cost"]')!
      .textContent!.replace(/\s+/g, ' ');
    expect(said).to.match(/such as the summary, cost \$0\.25\d* .*more\./);
  });

  it('prints one word once when the connection and the sign-in agree', async () => {
    const data = evidence();
    data.asked_by.connection = data.asked_by.sign_in = 'Custom';
    const el = await mount(data);
    expect(el.shadowRoot!.textContent).to.contain('Jane Doe · Custom');
    expect(el.shadowRoot!.textContent).not.to.contain('Custom · Custom');
    // The same agent spelled another way is no second fact.
    expect(
      askedByText({
        ...data.asked_by,
        connection: 'Claude Code',
        sign_in: 'Claude code ',
      })
    ).to.equal('Jane Doe · Claude Code');
    expect(
      askedByText({
        ...data.asked_by,
        connection: 'Claude Code',
        sign_in: 'Agent sign-in',
      })
    ).to.equal('Jane Doe · Claude Code · Agent sign-in');
  });

  it('says that the agent behind a held call has gone', async () => {
    const data = evidence();
    data.rules = {
      ...data.rules,
      total: 1,
      agent_gone: 1,
      rows: [
        {
          id: 'r1',
          tool_name: 'deploy_site',
          server_name: null,
          rule_name: null,
          status: 'pending',
          agent_gone: true,
          requested_at: null,
          href: '/console/approvals/r1',
        },
      ],
    };
    const root = (await mount(data)).shadowRoot!;
    expect(root.textContent).to.contain('1 held call · 1 no longer waiting');
    expect(root.querySelector('li sl-badge')!.textContent).to.equal(
      'Agent no longer waiting'
    );
  });

  it('says why there is no summary while summaries are off', async () => {
    const data = evidence();
    const without = await mount(data);
    expect(without.shadowRoot!.textContent).to.contain(
      'No summary was recorded.'
    );
    data.result.summaries_off_since = '2026-01-02T05:10:00Z';
    data.result.summaries_off_reason = 'turned off in the account settings';
    const el = await mount({ ...data });
    const line = el.shadowRoot!.querySelector('[data-testid="summaries-off"]')!;
    expect(line.textContent!.replace(/\s+/g, ' ')).to.match(
      /Session summaries are off since .*2026.*: turned off in the account settings\./
    );
    expect(line.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/settings/account#session-summaries'
    );
  });

  it('says where a call that nobody answered went on', async () => {
    const data = evidence();
    const held = (id: string, local_prompt: 'ran' | 'unknown' | null) => ({
      id,
      tool_name: 'Bash',
      server_name: null,
      rule_name: null,
      status: 'expired',
      local_prompt,
      requested_at: null,
      href: `/console/approvals/${id}`,
    });
    data.rules = {
      ...data.rules,
      total: 3,
      other: 3,
      rows: [held('r1', 'unknown'), held('r2', 'ran'), held('r3', null)],
    };
    const root = (await mount(data)).shadowRoot!;
    expect(
      [...root.querySelectorAll('li sl-badge')].map((chip) => chip.textContent)
    ).to.deep.equal([
      'Not answered in Preloop',
      'Allowed in the terminal',
      'Not answered',
    ]);
  });

  it('reads spend by model only when it is opened', async () => {
    const el = await mount(evidence());
    expect(read.callCount).to.equal(0);
    open(el);
    await waitUntil(() => text(el).includes('example-large'));
    expect(text(el)).to.match(/example-large \$1\.25\d* est\. · 2 requests/);
    expect(text(el)).to.contain('example-small Unpriced · 1 request');
    expect(text(el)).to.contain(
      'example-plan Covered by subscription · 3 requests'
    );
    expect(read.callCount).to.equal(1);
  });

  it('says what refused the summary of a session', async () => {
    const shown = async (reason: string, summary: string | null = null) => {
      const data = evidence();
      data.result.summary = summary;
      data.result.summary_failure_reason = reason;
      const el = await mount(data);
      return el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    };
    expect(await shown('budget_denied')).to.contain(
      'No summary: a budget refused'
    );
    expect(await shown('plan_refused:402')).to.contain(
      'No summary: the plan refused'
    );
    expect(await shown('no_default_model')).to.contain(
      'No summary: the account has no model that can write it'
    );
    // An older summary stays, with the reason it is not newer.
    const both = await shown('budget_denied', 'Checked the form.');
    expect(both).to.contain('Checked the form.');
    expect(both).to.contain('Summary not updated: a budget refused');
    const other = await shown('provider_error:Example');
    expect(other).to.contain('No summary was recorded.');
    expect(other).not.to.contain('provider_error');
  });

  it('names the account setting before an older refusal', async () => {
    const data = evidence();
    data.result.summary = null;
    data.result.summary_failure_reason = 'budget_denied';
    data.result.summaries_off_since = '2026-01-02T10:00:00Z';
    data.result.summaries_off_reason = 'turned off in the account settings';
    const el = await mount(data);
    const said = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(said).to.match(
      /No summary\. Session summaries are off since .+: turned off in the account settings\./
    );
    expect(said).not.to.contain('a budget refused');
    expect(said).not.to.contain('No summary was recorded.');
  });

  it('offers no split to a person who may not see cost', async () => {
    const el = await mount(evidence({ visible: false }));
    expect(models(el)).to.equal(null);
  });

  it('shows no figures when the detail read withholds cost', async () => {
    read.callsFake(
      async () => new Response(JSON.stringify(detail({ cost_withheld: true })))
    );
    const el = await mount(evidence());
    open(el);
    await waitUntil(() => text(el).includes('needs permission'));
    expect(text(el)).not.to.contain('example-large');
  });

  it('says a failed read failed and tries again', async () => {
    read.onFirstCall().resolves(new Response('{}', { status: 500 }));
    const el = await mount(evidence());
    open(el);
    await waitUntil(() => text(el).includes('could not load'));
    models(el)!.shadowRoot!.querySelector('button')!.click();
    await waitUntil(() => text(el).includes('example-large'));
  });
});
