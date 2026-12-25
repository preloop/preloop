import { expect } from '@open-wc/testing';
import type {
  ActivityItem,
  BriefingSection,
  UsageDetails,
} from '../console-briefing-api';
import {
  activitySentence,
  activityText,
  complianceText,
  deliveryText,
  gatewayText,
  inventoryText,
  matchingLimit,
  priorDelta,
  trendLabel,
  usageText,
} from './briefing-format';

const at = '2026-12-16T12:00:00Z';
function env<D, I = Record<string, unknown>>(
  extra: Partial<BriefingSection<D, I>> & { details: D }
): BriefingSection<D, I> {
  return {
    section: 'x',
    scope: 's'.repeat(64),
    range: '30d',
    since: at,
    until: at,
    prior_since: at,
    prior_until: at,
    as_of: at,
    buckets: [],
    visible: true,
    unit: 'x',
    headline: 0,
    prior: null,
    coverage: {},
    items: [],
    next_cursor: null,
    ...extra,
  } as BriefingSection<D, I>;
}

const facts = {
  requests: 26300,
  failed: 0,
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

const monthly = {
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
};

describe('Home row words', () => {
  describe('Usage', () => {
    it('leads with estimated spend against a limit of the same period', () => {
      const text = usageText(
        env<UsageDetails>({
          headline: 1284,
          details: { current: facts, budgets: [monthly] },
        }),
        'dollars'
      );
      expect(text.headline).to.equal('$1,284.00 est.');
      expect(text.sub).to.equal('of $2,000.00');
      expect(text.sentence).to.equal('48.2M tokens used in 30d.');
    });

    it('uses spend alone without a matching limit', () => {
      const calendar = { ...monthly, matches_range: false };
      const text = usageText(
        env<UsageDetails>({ details: { current: facts, budgets: [calendar] } }),
        'dollars'
      );
      expect(text.sub).to.equal(undefined);
      expect(text.headline).to.equal('$1,284.00 est.');
    });

    it('swaps to tokens and moves spend against the limit into the sentence', () => {
      const text = usageText(
        env<UsageDetails>({ details: { current: facts, budgets: [monthly] } }),
        'tokens'
      );
      expect(text.headline).to.equal('48.2M tokens');
      expect(text.sentence).to.equal('$1,284.00 est. of $2,000.00 in 30d.');
    });

    it('labels missing prices and never compares a partial total with a limit', () => {
      const data = env<UsageDetails>({
        coverage: { unpriced: 12 },
        details: {
          current: { ...facts, dollars: null, unpriced: 12 },
          budgets: [monthly],
        },
      });
      expect(matchingLimit(data.details, data.coverage)).to.equal(null);
      const text = usageText(data, 'dollars');
      expect(text.headline).to.equal('Price unavailable');
      expect(text.sentence).to.equal(
        '12 requests have no price, so spend reads low.'
      );
      // Known tokens stay visible.
      expect(text.sub).to.equal('48.2M tokens');
      // The button is only for someone who can set a price.
      expect(text.action).to.equal(undefined);
      expect(
        usageText(data, 'dollars', { pricing: true }).action?.label
      ).to.equal('See models');
      expect(usageText(data, 'dollars', { prices: true }).action).to.deep.equal(
        {
          label: 'Set prices',
          href: '/console/spend/pricing?show=missing',
        }
      );
    });

    it('puts a reached limit before missing prices', () => {
      const data = env<UsageDetails>({
        coverage: { unpriced: 12 },
        details: {
          current: { ...facts, unpriced: 12 },
          budgets: [{ ...monthly, spend: 2000 }],
        },
      });
      const text = usageText(data, 'dollars', { budgets: true, prices: true });
      expect(text.sentence).to.equal(
        'The monthly limit of $2,000.00 is reached.'
      );
      expect(text.action).to.deep.equal({
        label: 'Raise limit',
        run: 'limits',
      });
    });

    it('keeps a budget-only account visible without inventing spend', () => {
      const text = usageText(
        env<UsageDetails>({
          details: { budgets: [{ ...monthly, matches_range: false }] },
        }),
        'dollars'
      );
      expect(text.headline).to.equal('Budgets');
      expect(text.sentence).to.equal('Monthly limit $2,000.00.');
    });
  });

  it('never reads a missing prior as zero', () => {
    expect(priorDelta(10, null, '30d')).to.equal(null);
    expect(priorDelta(12, 10, '7d')).to.equal('+20% vs the previous 7d');
    expect(priorDelta(0, 0, '7d')).to.equal('Same as the previous 7d');
    expect(priorDelta(5, 0, '7d')).to.equal(null);
    expect(priorDelta(12, 10, 'this-month')).to.equal(
      '+20% vs the same part of last month'
    );
    expect(priorDelta(0, 0, 'today')).to.equal(
      'Same as the same part of yesterday'
    );
  });

  describe('Activity', () => {
    const item = (extra: Partial<ActivityItem>): ActivityItem => ({
      id: 'e',
      kind: 'tool',
      at,
      status: 'executed',
      subject: 'jira_search_issues',
      count: 1,
      ids: ['e'],
      case_id: null,
      approval_id: null,
      execution_id: null,
      flow_id: null,
      agent_id: null,
      agent_name: 'Support agent',
      audit_id: null,
      ...extra,
    });

    it('leads with a failure before routine work', () => {
      const text = activityText(
        env({
          unit: 'calls',
          headline: 13800,
          details: {},
          items: [
            item({}),
            item({
              id: 'r',
              kind: 'run',
              subject: 'Nightly check',
              status: 'FAILED',
            }),
          ],
        })
      );
      expect(text.headline).to.equal('13.8K calls');
      expect(text.sentence).to.equal('Nightly check run failed.');
    });

    it('says how many calls and runs failed, and offers the list', () => {
      const read = (errors: number, failed_runs: number) =>
        activityText(
          env({
            unit: 'calls',
            headline: 90,
            details: { counts: { calls: 90, work: 3, errors, failed_runs } },
            items: [item({})],
          })
        );
      expect(read(4, 1).sentence).to.equal(
        '4 calls failed or were refused and 1 run failed in 30d.'
      );
      expect(read(4, 1).action).to.deep.equal({
        label: 'See failures',
        run: 'failures',
      });
      expect(read(0, 0).sentence).to.equal(
        'Nothing failed or was refused in 30d.'
      );
      expect(read(0, 0).action).to.equal(undefined);
    });

    it('never says nothing failed above a list of failures', () => {
      const read = (status: string) =>
        activityText(
          env({
            headline: 9,
            details: {
              counts: { calls: 9, work: 0, errors: 0, failed_runs: 0 },
              digest: {
                exceptions: [
                  item({ kind: 'approval', subject: 'send_mail', status }),
                ],
                more: 0,
                events: 9,
                routine: [],
              },
            },
            items: [item({})],
          })
        );
      expect(read('declined').sentence).to.contain('send_mail');
      expect(read('declined').action?.run).to.equal('failures');
      expect(read('pending').sentence).to.equal(
        'Nothing failed or was refused in 30d.'
      );
    });

    it('says a refused page read plainly and never as a failure', () => {
      expect(
        activitySentence(
          item({
            kind: 'audit',
            subject: 'permission_check',
            status: 'not_permitted',
          })
        )
      ).to.equal('Support agent · Access was not allowed');
    });

    it('counts cases when there are no calls', () => {
      const text = activityText(
        env({ unit: 'cases', headline: 3, details: {}, items: [] })
      );
      expect(text.headline).to.equal('3 cases');
    });

    it('distinguishes a policy result from execution, missing identities and denied searches', () => {
      const phrase = (subject: string, status: string, object_name?: string) =>
        activitySentence(item({ kind: 'audit', subject, status, object_name }));
      expect(phrase('approval_notification_sent', 'skipped')).to.equal(
        'Support agent · Approval notification skipped'
      );
      expect(phrase('policy_allow', 'allow', 'list_changes')).to.equal(
        'A rule allowed Support agent to call list_changes'
      );
      expect(phrase('approval_approved', 'approved', 'submit_change')).to.equal(
        'Support agent approved submit_change'
      );
      expect(phrase('session_content_search', 'denied')).to.equal(
        'Support agent · Session search denied'
      );
      expect(phrase('artifact_read', 'denied')).to.equal(
        'Support agent · Artifact read denied'
      );
      expect(phrase('approval_tool_executed', 'failed')).to.include(
        'Approved call failed'
      );
      expect(
        phrase('model_gateway_request', 'budget_denied', 'small-model')
      ).to.include('small-model blocked: the reason was not recorded');
      for (const [reason, said] of [
        ['model_not_allowed', 'this model is not allowed'],
        ['limit_turns', 'the run reached its turn limit'],
        ['limit_budget', 'a budget was reached'],
      ])
        expect(
          activitySentence({
            id: 'b',
            kind: 'audit',
            at,
            status: 'budget_denied',
            subject: 'model_gateway_request',
            object_name: 'small-model',
            denied_by: reason,
          } as ActivityItem)
        ).to.include('small-model blocked: ' + said);
      const refused = {
        id: 'r',
        kind: 'tool',
        at,
        status: 'denied',
        subject: 'db_delete_table',
        actor_name: 'You',
        tool_set: 'Lookup only',
      } as ActivityItem;
      expect(activitySentence(refused)).to.equal(
        'You were blocked from calling db_delete_table: outside tool set Lookup only'
      );
      expect(phrase('configuration_change', 'success', 'tool_rule')).to.equal(
        'Support agent changed a tool rule'
      );
      expect(
        activitySentence(
          item({
            kind: 'audit',
            subject: 'runtime_session_ended',
            agent_name: null,
          })
        )
      ).to.equal('A session ended');
      expect(
        activitySentence(
          item({
            kind: 'audit',
            subject: 'user.login',
            status: 'failure',
            agent_name: null,
          })
        )
      ).to.equal('Sign-in failed');
    });

    it('says audit actions in words, not identifiers', () => {
      expect(
        activitySentence(
          item({ kind: 'audit', subject: 'policy_deny', agent_name: null })
        )
      ).to.equal('A rule blocked a call');
    });
  });

  it('uses whichever unit means are available on Delivery', () => {
    for (const [pr, review, sentence] of [
      [1.84, 0.06, 'Pull requests cost $1.84 est. each, reviews $0.06.'],
      [1.84, null, 'Pull requests cost $1.84 est. each.'],
      [null, 0.06, 'Reviews cost $0.06 est. each.'],
      [null, null, '3 reviews and 2 issues.'],
    ] as const) {
      expect(
        deliveryText(
          env({
            headline: 5,
            details: {
              counts: { review: 3, issue: 2 },
              per_pull_request_usd: pr,
              per_review_usd: review,
            },
          })
        ).sentence
      ).to.equal(sentence);
    }
  });

  it('gives Delivery its cost per output, or its kinds when unpriced', () => {
    expect(
      deliveryText(
        env({
          headline: 84,
          details: { counts: { review: 84 }, per_output_usd: 0.04 },
        })
      )
    ).to.deep.equal({
      headline: '84 outputs',
      sentence: 'Reviews cost $0.04 est. each.',
    });
    expect(
      deliveryText(
        env({
          headline: 5,
          details: { counts: { review: 3, issue: 2 }, per_output_usd: null },
        })
      ).sentence
    ).to.equal('3 reviews and 2 issues.');
    expect(
      deliveryText(env({ headline: 0, details: { counts: {} } })).sentence
    ).to.equal('No outputs in 30d.');
  });

  describe('Compliance', () => {
    it('names the first finding', () => {
      const text = complianceText(
        env({
          headline: 1,
          details: { partial: false, checked: ['unapproved-extensions'] },
          items: [
            {
              id: 'unapproved-extensions',
              scope: 'now',
              value: 1,
              state: 'measured',
              target: 'extensions',
            },
          ],
        })
      );
      expect(text.headline).to.equal('1 finding');
      expect(text.sentence).to.equal('1 unapproved extension is loaded.');
      expect(text.action).to.equal(undefined);
    });

    it('names what is wrong now before what the rules did, with its fix', () => {
      const check = (id: string, scope: string, value: number) => ({
        id,
        scope,
        value,
        state: 'measured',
        target: 'agents',
      });
      const data = env({
        headline: 25,
        details: { partial: false, checked: [] },
        items: [
          check('policy-blocks', 'period', 3),
          check('not-onboarded', 'now', 22),
        ] as never[],
      });
      const text = complianceText(data, () => ({ href: '/console/agents' }));
      expect(text.sentence).to.equal('22 discovered agents are not onboarded.');
      expect(text.action).to.deep.equal({
        label: 'Onboard',
        href: '/console/agents',
      });
    });

    it('never reads unmeasured checks as clean', () => {
      const text = complianceText(
        env({
          headline: null,
          details: { partial: true, checked: [] },
          items: [
            {
              id: 'outside-runner',
              scope: 'now',
              value: null,
              state: 'unmeasured',
              target: 'runners',
            },
          ],
        })
      );
      expect(text.headline).to.equal('Incomplete');
      expect(text.sentence).to.equal('Some checks could not be measured.');
    });

    it('counts a measured clean result as evidence', () => {
      const text = complianceText(
        env({
          headline: 0,
          details: { partial: false, checked: ['redactions', 'policy-blocks'] },
          items: [
            {
              id: 'redactions',
              scope: 'period',
              value: 0,
              state: 'measured',
              target: 'redaction_applied',
            },
            {
              id: 'policy-blocks',
              scope: 'period',
              value: 0,
              state: 'measured',
              target: 'policy_deny',
            },
          ],
        })
      );
      expect(text).to.deep.equal({
        headline: 'No findings',
        sentence: 'All 2 checks are clear.',
      });
    });
  });

  describe('Gateway', () => {
    const plane = (served: boolean, requests: number) => ({
      served,
      requests,
      failed: 0,
      endpoints: [],
      docs: '',
    });
    it('says which endpoints served traffic', () => {
      expect(
        gatewayText(
          env({
            unit: 'requests',
            headline: 10,
            details: {
              planes: { model: plane(true, 10), tool: plane(true, 4) },
            },
          })
        ).sentence
      ).to.equal('Both endpoints served traffic. No requests failed.');
      expect(
        gatewayText(
          env({
            unit: 'requests',
            headline: 10,
            details: {
              planes: { model: plane(true, 10), tool: plane(false, 0) },
            },
          })
        ).sentence
      ).to.equal(
        'The model gateway served traffic; the tool firewall was idle. No requests failed.'
      );
    });

    it('says what most failures have in common, and claims no more than it read', () => {
      const text = (failed: number, count: number, named: number) =>
        gatewayText(
          env({
            unit: 'requests',
            headline: 100_000,
            details: {
              planes: {
                model: {
                  ...plane(true, 100_000),
                  failed,
                  failures: [
                    {
                      status_code: 403,
                      count,
                      sampled: 50,
                      callers: [
                        {
                          type: 'agent' as const,
                          id: 'a',
                          name: 'Support agent',
                          count: named,
                        },
                      ],
                    },
                  ],
                },
              },
            },
          })
        );
      expect(text(6000, 5000, 40).sentence).to.equal(
        '6K requests failed, mostly 403 from Support agent.'
      );
      expect(text(6000, 5000, 40).action).to.deep.equal({
        label: 'See cause',
        run: 'causes',
      });
      expect(text(6000, 5000, 20).sentence).to.equal(
        '6K requests failed, mostly 403.'
      );
      expect(text(6000, 2000, 50).sentence).to.equal('6K requests failed.');
      // A handful in a hundred thousand is said, without a button.
      expect(text(3, 3, 50).sentence).to.equal(
        '3 requests failed, all 403 from Support agent.'
      );
      expect(text(3, 3, 50).action).to.equal(undefined);
    });

    it('counts tool calls on a tools-only account and keeps an idle connection', () => {
      const text = gatewayText(
        env({
          unit: 'calls',
          headline: 0,
          details: { planes: { tool: plane(false, 0) }, active_keys: 2 },
        })
      );
      expect(text.headline).to.equal('0 tool calls');
      expect(text.sentence).to.equal('No traffic yet. 2 active keys.');
    });
  });

  it('heads Inventory with the first populated tab', () => {
    expect(
      inventoryText(
        env({
          details: {
            counts: { agents: 0, flows: 12, tools: 375, people: 9 },
            first: 'flows',
          },
        })
      )
    ).to.deep.equal({
      headline: '12 flows',
      sentence: '375 tools, 9 people.',
    });
  });

  it('describes a trend in words, and says when there is no history', () => {
    expect(trendLabel('Outputs', [3, null, 9], '7d')).to.equal(
      'Outputs over the last 7 days: rising, from 3 to 9, peak 9'
    );
    expect(trendLabel('Outputs', [3, null], '7d')).to.equal(
      'Outputs: no history yet'
    );
    expect(trendLabel('Outputs', undefined, '7d')).to.equal(
      'Outputs: no history yet'
    );
  });
});
