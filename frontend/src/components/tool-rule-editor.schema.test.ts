import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './tool-rule-editor';
import type { ToolRuleEditor } from './tool-rule-editor';

/** stripe_api_write's input schema as the Stripe MCP server advertises it. */
const SCHEMA = {
  type: 'object',
  properties: {
    livemode: { type: 'boolean' },
    parameters: { type: 'object' },
    stripe_context: { type: 'string' },
    stripe_api_operation_id: {
      type: 'string',
      examples: ['PostCustomers', 'GetPaymentIntents'],
    },
  },
};

const REFUND_IDS = ['PostRefunds', 'PostChargesChargeRefunds'];

const ENTRY = {
  id: 'stripe',
  name: 'Stripe',
  hints: [
    {
      intent: 'refunds',
      label: 'a refund',
      tool: 'stripe_api_write',
      argument: 'stripe_api_operation_id',
      values: REFUND_IDS,
      condition: '',
    },
    {
      intent: 'reads',
      label: 'a read',
      tool: 'stripe_api_read',
      argument: 'x',
      equals: true,
      condition: '',
    },
  ],
};

const WORKFLOWS = [
  { id: 'wf-1', name: 'Default Approval Workflow', approval_type: 'standard' },
];

describe('ToolRuleEditor built from the tool schema', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.includes('/catalog-entry')) {
        return new Response(JSON.stringify(ENTRY), { status: 200 });
      }
      if (url.includes('/tools/recent-calls')) {
        return new Response(
          JSON.stringify([
            {
              arguments: {
                stripe_api_operation_id: 'PostRefunds',
                stripe_context: 'acct_example',
                livemode: false,
                parameters: { charge: 'ch_example' },
              },
            },
          ]),
          { status: 200 }
        );
      }
      return new Response('{}', { status: 200 });
    });
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  async function open(rule: any = null): Promise<ToolRuleEditor> {
    const el = (await fixture(
      html`<tool-rule-editor
        .open=${true}
        .rule=${rule}
        .workflows=${WORKFLOWS}
        .features=${{ policy_simulation: true }}
        .toolSchema=${SCHEMA}
        toolName="stripe_api_write"
        serverName="stripe"
        serverId="srv-1"
      ></tool-rule-editor>`
    )) as ToolRuleEditor;
    await waitUntil(
      () => (el as any)._hints.length > 0,
      'catalog hints never loaded'
    );
    await el.updateComplete;
    return el;
  }

  it('turns "Refunds" into a condition on the operation argument and says so', async () => {
    const el = await open();
    const root = el.shadowRoot!;
    const choices = root.querySelector('[data-testid="rule-hints"]')!;
    // Only this tool's intents are offered.
    expect(choices.textContent).to.contain('refund');
    expect(choices.textContent).to.not.contain('read');

    (choices.querySelector('sl-button') as HTMLElement).click();
    (el as any)._approvalWorkflowId = 'wf-1';
    await el.updateComplete;

    expect(
      root.querySelector('[data-testid="rule-sentence"]')!.textContent!.trim()
    ).to.equal(
      'When any agent calls Stripe stripe_api_write for a refund: ask for approval using Default Approval Workflow.'
    );

    let saved: any = null;
    el.addEventListener('save-rule', ((e: CustomEvent) => {
      saved = e.detail.formData;
    }) as EventListener);
    (el as any)._handleSave();
    expect(saved.condition_expression).to.equal(
      'args.stripe_api_operation_id in ["PostRefunds", "PostChargesChargeRefunds"]'
    );
    expect(saved.description).to.equal('Refund');
    const chips = root.querySelectorAll('[data-testid="value-chips"] sl-tag');
    expect(chips.length).to.equal(2);
    // Examples hide once there are values.
    expect(root.querySelector('[data-testid="value-suggestions"]')).to.not
      .exist;
    (chips[0] as HTMLElement).dispatchEvent(new CustomEvent('sl-remove'));
    await el.updateComplete;
    expect((el as any)._simpleValue).to.equal('PostChargesChargeRefunds');
  });

  it('reopens an "is one of" rule in the builder', async () => {
    const el = await open({
      id: 'r1',
      action: 'require_approval',
      condition_expression:
        'args.stripe_api_operation_id in ["PostRefunds", "PostChargesChargeRefunds"]',
      condition_type: 'cel',
      description: 'Refunds',
      is_enabled: true,
      approval_workflow_id: 'wf-1',
    });
    expect((el as any)._simpleField).to.equal('stripe_api_operation_id');
    expect((el as any)._simpleOperator).to.equal('in');
    expect((el as any)._simpleValue).to.equal(
      'PostRefunds, PostChargesChargeRefunds'
    );
  });

  it('offers schema examples as values and nested keys in free-form objects', async () => {
    const el = await open();
    (el as any)._simpleField = 'stripe_api_operation_id';
    await el.updateComplete;
    const suggestions = el.shadowRoot!.querySelector(
      '[data-testid="value-suggestions"]'
    )!;
    expect(suggestions.textContent).to.contain('Examples:');
    expect(suggestions.textContent).to.contain('PostCustomers');

    (el as any)._simpleField = 'parameters.amount';
    (el as any)._simpleOperator = '>';
    (el as any)._simpleValue = '10000';
    await el.updateComplete;
    const inner = el.shadowRoot!.querySelector('.inner-path') as any;
    expect(inner.value).to.equal('amount');
    expect((el as any)._buildSimpleExpression()).to.equal(
      'args.parameters.amount > 10000'
    );
  });

  it('tests the draft against the MCP server and recent real calls', async () => {
    const el = await open();
    (el as any)._simpleField = 'stripe_api_operation_id';
    (el as any)._simpleValue = 'PostRefunds';
    await el.updateComplete;
    const simulator = el.shadowRoot!.querySelector('policy-simulator') as any;
    expect(simulator.server).to.equal('stripe');
    await waitUntil(
      () => simulator.querySelector('[data-testid="recent-calls"]'),
      'recent calls not offered'
    );
    const button = simulator.querySelector(
      '[data-testid="recent-calls"] button'
    ) as HTMLButtonElement;
    expect(button.textContent).to.contain('PostRefunds');
    expect(button.textContent?.trim().startsWith('PostRefunds')).to.be.true;
    button.click();
    expect(JSON.parse(simulator._args).stripe_api_operation_id).to.equal(
      'PostRefunds'
    );
  });

  it('writes booleans as booleans', async () => {
    const el = await open();
    (el as any)._simpleField = 'livemode';
    (el as any)._simpleOperator = 'in';
    (el as any)._simpleValue = 'true';
    expect((el as any)._buildSimpleExpression()).to.equal(
      'args.livemode in [true]'
    );
    (el as any)._simpleField = 'livemode';
    (el as any)._simpleOperator = '==';
    (el as any)._simpleValue = 'true';
    expect((el as any)._buildSimpleExpression()).to.equal(
      'args.livemode == true'
    );
  });
});
