import { expect } from '@open-wc/testing';

import {
  describeCondition,
  describeRuleSentence,
  schemaPaths,
  testedArguments,
  type RuleHint,
} from './rule-words';

/** stripe_api_write's input schema as the Stripe MCP server advertises it. */
const STRIPE_WRITE_SCHEMA = {
  type: 'object',
  required: ['stripe_api_operation_id', 'stripe_context', 'livemode'],
  properties: {
    livemode: {
      type: 'boolean',
      description: 'Whether to operate in livemode',
    },
    parameters: {
      type: 'object',
      description: 'All path, query and body values',
    },
    stripe_context: { type: 'string' },
    human_confirmation: {
      type: 'object',
      properties: { approval_token: { type: 'string' } },
    },
    stripe_api_operation_id: {
      type: 'string',
      examples: ['PostCustomers', 'GetPaymentIntents'],
    },
  },
};

const REFUNDS: RuleHint = {
  intent: 'refunds',
  label: 'a refund',
  tool: 'stripe_api_write',
  argument: 'stripe_api_operation_id',
  values: ['PostRefunds', 'PostChargesChargeRefunds'],
  condition: '',
};

const LIVE: RuleHint = {
  intent: 'live_writes',
  label: 'a live-mode write',
  tool: 'stripe_api_write',
  argument: 'livemode',
  equals: true,
  condition: 'args.livemode == true',
};

describe('rule words', () => {
  it('lists nested paths, schema examples and free-form objects', () => {
    const paths = schemaPaths(STRIPE_WRITE_SCHEMA);
    expect(paths.map((p) => p.path)).to.deep.equal([
      'livemode',
      'parameters',
      'stripe_context',
      'human_confirmation',
      'human_confirmation.approval_token',
      'stripe_api_operation_id',
    ]);
    const op = paths.find((p) => p.path === 'stripe_api_operation_id')!;
    expect(op.suggestions).to.deep.equal([
      'PostCustomers',
      'GetPaymentIntents',
    ]);
    expect(paths.find((p) => p.path === 'livemode')!.suggestions).to.deep.equal(
      ['true', 'false']
    );
    expect(paths.find((p) => p.path === 'parameters')!.freeForm).to.be.true;
    expect(paths.find((p) => p.path === 'human_confirmation')!.freeForm).to.be
      .false;
  });

  it('names a known intent instead of listing operation ids', () => {
    expect(
      describeCondition(
        {
          field: 'stripe_api_operation_id',
          operator: 'in',
          value: 'PostChargesChargeRefunds, PostRefunds',
        },
        [REFUNDS]
      )
    ).to.equal('for a refund');
    expect(
      describeCondition({ field: 'livemode', operator: '==', value: 'true' }, [
        LIVE,
      ])
    ).to.equal('for a live-mode write');
  });

  it('states amounts in both units', () => {
    expect(
      describeCondition(
        { field: 'parameters.amount', operator: '>', value: '5000' },
        [],
        [
          {
            tool: 'stripe_api_write',
            argument: 'parameters.amount',
            minor_units: 100,
            units_label: 'cents',
          },
        ]
      )
    ).to.equal(
      "when the amount is over 50.00 in the payment's currency (5000 cents)"
    );
  });

  it('reads any other condition as words', () => {
    expect(
      describeCondition({
        field: 'parameters.amount',
        operator: '>',
        value: '10000',
      })
    ).to.equal('when parameters.amount is more than 10000');
    expect(
      describeCondition({
        field: 'region',
        operator: 'in',
        value: 'a, b, c, d',
      })
    ).to.equal('when region is one of a, b, c and 1 more');
  });

  it('builds the same sentence the AI rule author returns', () => {
    expect(
      describeRuleSentence({
        serverLabel: 'Stripe',
        toolName: 'stripe_api_write',
        action: 'require_approval',
        workflowName: 'Default Approval Workflow',
        conditions: [
          {
            field: 'stripe_api_operation_id',
            operator: 'in',
            value: 'PostRefunds, PostChargesChargeRefunds',
          },
        ],
        hints: [REFUNDS],
      })
    ).to.equal(
      'When any agent calls Stripe stripe_api_write for a refund: ask for approval using Default Approval Workflow.'
    );
    expect(
      describeRuleSentence({
        toolName: 'stripe_api_read',
        action: 'allow',
        conditions: [{ field: '', operator: '==', value: '' }],
      })
    ).to.equal(
      'When any agent calls stripe_api_read: let it run without approval.'
    );
  });

  it('shows the values the matched rule tested', () => {
    expect(
      testedArguments(
        'args.stripe_api_operation_id in ["PostRefunds"] && args.parameters.amount > 5000',
        {
          stripe_api_operation_id: 'PostRefunds',
          parameters: { amount: 7000, charge: 'ch_example' },
        }
      )
    ).to.deep.equal([
      ['stripe_api_operation_id', 'PostRefunds'],
      ['parameters.amount', '7000'],
    ]);
    expect(testedArguments(null, {})).to.deep.equal([]);
  });
});
