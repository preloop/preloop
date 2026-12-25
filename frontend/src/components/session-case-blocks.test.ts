import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { SessionCase } from '../session-reader-api';
import './session-case-blocks';
import type { SessionCaseBlocks } from './session-case-blocks';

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

  it('names the model list that left the session without a summary', async () => {
    const shown = async (
      reason: string | null,
      summary: string | null = null
    ) => {
      const data = evidence();
      data.result.summary = summary;
      data.result.summary_failure_reason = reason;
      const el = await mount(data);
      return el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    };
    const agent =
      'No summary: openai/example-small is not allowed for this agent';
    expect(await shown('model_not_allowed:openai/example-small')).to.contain(
      agent
    );
    expect(
      await shown('model_not_allowed_elsewhere:openai/example-small')
    ).to.contain('No summary: another model list refuses openai/example-small');
    expect(await shown('model_not_allowed_by_flow:m')).to.contain(
      'No summary: the model list of the flow refuses m'
    );
    expect(await shown('model_not_allowed_by_key:m')).to.contain(
      'No summary: the model list of your API key refuses m'
    );
    expect(await shown('model_not_allowed_also_elsewhere:m')).to.contain(
      'No summary: m is not allowed for this agent, and another model list refuses it too'
    );
    // An older summary stays, with the reason it is not newer.
    const both = await shown('model_not_allowed:m', 'Checked the form.');
    expect(both).to.contain('Checked the form.');
    expect(both).to.contain('Summary not updated: m is not allowed');
    const other = await shown('provider_error:Example');
    expect(other).to.contain('No summary was recorded.');
    expect(other).not.to.contain('provider_error');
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
