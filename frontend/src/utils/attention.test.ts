import { expect } from '@open-wc/testing';
import {
  prepareExtensionAttentionItem,
  type ExtensionAttentionItem,
} from './attention-extension';

import {
  ATTENTION_KIND_META,
  ATTENTION_KIND_ORDER,
  answeredItemId,
  answerProvenance,
  attentionKindChipLabel,
  deriveAttentionItems,
  errorHeadline,
  groupAttentionItems,
  type AttentionInputs,
} from './attention';

const NOW = new Date('2026-09-02T12:00:00Z');

function minutesAgo(minutes: number): string {
  return new Date(NOW.getTime() - minutes * 60000).toISOString();
}

function minutesFromNow(minutes: number): string {
  return new Date(NOW.getTime() + minutes * 60000).toISOString();
}

function daysAgo(days: number): string {
  return new Date(NOW.getTime() - days * 86400000).toISOString();
}

function daysFromNow(days: number): string {
  return new Date(NOW.getTime() + days * 86400000).toISOString();
}

function agentFixture(overrides: Record<string, unknown> = {}): any {
  return {
    id: 'agent-1',
    display_name: 'Hermes',
    agent_kind: 'hermes',
    session_source_id: 'hermes-principal',
    lifecycle_state: 'active',
    activity_status: 'idle',
    onboarding_state: 'fully_onboarded',
    live_validation_status: 'passed',
    last_seen_at: minutesAgo(30),
    ...overrides,
  };
}

function sessionFixture(overrides: Record<string, unknown> = {}): any {
  return {
    id: 'session-1',
    runtime_principal_id: 'hermes-principal',
    session_source_id: 'hermes-principal',
    started_at: minutesAgo(60),
    last_activity_at: minutesAgo(10),
    failed_requests: 0,
    ...overrides,
  };
}

function failureFixture(overrides: Record<string, unknown> = {}): any {
  return {
    api_usage_id: 'usage-1',
    timestamp: minutesAgo(5),
    status_code: 500,
    outcome: 'error',
    endpoint: '/openai/v1/chat/completions',
    model_alias: 'deepseek/deepseek-v4-pro',
    provider_name: 'deepseek',
    ...overrides,
  };
}

function derive(inputs: AttentionInputs) {
  return deriveAttentionItems({ now: NOW, ...inputs }).items;
}

describe('deriveAttentionItems', () => {
  describe('plugin extensions', () => {
    const extension: ExtensionAttentionItem = {
      id: 'example',
      source: 'example:configuration',
      title: 'Review example',
      detail: 'Configuration changed',
      href: '/console/settings/example',
      severity: 'action',
      opened_at: minutesAgo(10),
    };

    it('bounds stable namespaced identities and fingerprints at contract limits', async () => {
      const raw = {
        ...extension,
        id: 'é'.repeat(255),
        source: '界'.repeat(255),
        title: 't'.repeat(500),
        detail: 'd'.repeat(4000),
      };
      const prepared = await prepareExtensionAttentionItem(raw);
      const item = derive({ extensionItems: [prepared] })[0];
      expect(item.id.length).to.be.at.most(255);
      expect(item.fingerprint.length).to.be.at.most(4096);
      expect(await prepareExtensionAttentionItem(raw)).to.deep.equal(prepared);
      const other = await prepareExtensionAttentionItem({
        ...raw,
        source: 'other',
      });
      expect(other.dismissalId).not.to.equal(item.id);
    });

    it('allows only local console destinations', async () => {
      for (const href of [
        'https://example.com',
        '//example.com',
        '/console\\evil',
        '/console/\ninvalid',
        '/console-other',
      ]) {
        expect(
          derive({
            extensionItems: [
              await prepareExtensionAttentionItem({ ...extension, href }),
            ],
          })
        ).to.have.length(0);
      }
      expect(
        derive({
          extensionItems: [await prepareExtensionAttentionItem(extension)],
        })[0].href
      ).to.equal(extension.href);
    });

    it('maps action to warning and info to neutral low', async () => {
      for (const [severity, expected] of [
        ['action', 'warning'],
        ['info', 'low'],
      ] as const) {
        const item = await prepareExtensionAttentionItem({
          ...extension,
          severity,
        });
        expect(derive({ extensionItems: [item] })[0].severity).to.equal(
          expected
        );
      }
    });

    it('keeps dismissals until displayed evidence or the incident changes', async () => {
      const prepared = await prepareExtensionAttentionItem(extension);
      const dismissals = [
        {
          item_id: prepared.dismissalId,
          fingerprint: prepared.fingerprint,
          reason: 'expected',
        },
      ];
      expect(derive({ extensionItems: [prepared], dismissals })).to.have.length(
        0
      );
      for (const change of [
        { detail: 'New evidence' },
        { opened_at: minutesAgo(1) },
      ]) {
        const changed = await prepareExtensionAttentionItem({
          ...extension,
          ...change,
        });
        const items = derive({ extensionItems: [changed], dismissals });
        expect(items).to.have.length(1);
        expect(items[0].id).to.equal(prepared.dismissalId);
        expect(items[0].fingerprint).not.to.equal(prepared.fingerprint);
      }
    });
  });

  describe('approvals', () => {
    it('emits a critical item per pending request with agent and relative time', () => {
      const items = derive({
        approvals: [
          {
            id: 'approval-1',
            tool_name: 'shell.run',
            summary: 'Deploy to production',
            status: 'pending',
            requested_at: minutesAgo(5),
            managed_agent_name: 'Hermes',
          },
        ],
      });

      expect(items).to.have.length(1);
      expect(items[0].id).to.equal('approval:approval-1');
      expect(items[0].kind).to.equal('approval');
      expect(items[0].severity).to.equal('critical');
      expect(items[0].title).to.equal('Deploy to production');
      expect(items[0].detail).to.equal('Hermes · pending 5m');
      expect(items[0].href).to.equal('/console/approval/approval-1');
    });

    it('does not present a request as live once its agent has gone', () => {
      const pending = {
        tool_name: 'deploy_site',
        status: 'pending',
        managed_agent_name: 'Hermes',
        expires_at: minutesAgo(-30),
      };
      const items = derive({
        approvals: [
          {
            ...pending,
            id: 'gone',
            requested_at: minutesAgo(5),
            rule_context: { caller_stopped_at: minutesAgo(4) },
          },
          { ...pending, id: 'live', requested_at: minutesAgo(1) },
        ],
      });

      expect(items.map((item) => item.id)).to.deep.equal([
        'approval:live',
        'approval:gone',
      ]);
      expect(items[1].severity).to.equal('warning');
      expect(items[1].detail).to.equal(
        'Hermes · Agent no longer waiting · pending 5m'
      );
      expect(items[1].approval!.expiresAt).to.equal(null);
    });

    it('falls back to the tool name and prefixes questions', () => {
      const items = derive({
        approvals: [
          {
            id: 'approval-2',
            tool_name: 'github.merge',
            requested_at: minutesAgo(1),
          },
          {
            id: 'approval-3',
            tool_name: 'ask.user',
            summary: 'Which branch?',
            is_question: true,
            requested_at: minutesAgo(1),
          },
        ],
      });

      const titles = items.map((item) => item.title);
      expect(titles).to.include('github.merge');
      expect(titles).to.include('Question: Which branch?');
    });

    it('carries what a row needs to decide in place, deadline included', () => {
      const [item] = derive({
        approvals: [
          {
            id: 'approval-5',
            tool_name: 'shell.run',
            summary: 'Deploy to production',
            requested_at: minutesAgo(5),
            expires_at: minutesFromNow(20),
            managed_agent_name: 'Hermes',
          },
        ],
      });

      const { attribution, ...decision } = item.approval!;
      expect(decision).to.deep.equal({
        id: 'approval-5',
        toolName: 'shell.run',
        requester: 'Hermes',
        expiresAt: minutesFromNow(20),
        isQuestion: false,
      });
      // The row also carries who asked, so it can be attributed in place.
      expect(attribution?.managed_agent_name).to.equal('Hermes');
    });

    it('carries the resolved agent, key, session and run to the row', () => {
      const [item] = derive({
        approvals: [
          {
            id: 'approval-6',
            tool_name: 'shell.run',
            requested_at: minutesAgo(2),
            // The denormalized name is empty; the resolved one is not, which
            // is exactly the case that used to render as "AI agent".
            managed_agent_name: null,
            agent: {
              id: 'agent-1',
              name: 'Claude Code (laptop)',
              kind: 'claude_code',
            },
            api_key: { id: 'key-1', name: 'claude-code-laptop' },
            session: { id: 'session-1', subject: 'feature/attribution' },
            flow_execution: {
              id: 'exec-1',
              flow_id: 'flow-1',
              flow_name: 'Nightly audit',
            },
          },
        ],
      });

      expect(item.approval?.requester).to.equal('Claude Code (laptop)');
      expect(item.detail).to.contain('Claude Code (laptop)');
      expect(item.approval?.attribution?.api_key?.name).to.equal(
        'claude-code-laptop'
      );
      expect(item.approval?.attribution?.session?.subject).to.equal(
        'feature/attribution'
      );
      expect(item.approval?.attribution?.flow_execution?.flow_name).to.equal(
        'Nightly audit'
      );
    });

    it('carries a key-only caller without inventing an agent', () => {
      const [item] = derive({
        approvals: [
          {
            id: 'approval-7',
            tool_name: 'shell.run',
            requested_at: minutesAgo(2),
            api_key: { id: 'key-2', name: 'ci-deploy' },
          },
        ],
      });

      expect(item.approval?.requester).to.equal('');
      expect(item.detail).to.not.contain('AI agent');
      expect(item.approval?.attribution?.api_key?.name).to.equal('ci-deploy');
      expect(item.approval?.attribution?.agent).to.equal(undefined);
    });

    it('puts the soonest deadline first, undated approvals after them', () => {
      const items = derive({
        approvals: [
          {
            id: 'no-deadline',
            tool_name: 'a',
            requested_at: minutesAgo(1),
          },
          {
            id: 'later',
            tool_name: 'b',
            requested_at: minutesAgo(30),
            expires_at: minutesFromNow(45),
          },
          {
            id: 'soonest',
            tool_name: 'c',
            requested_at: minutesAgo(90),
            expires_at: minutesFromNow(4),
          },
        ],
      });

      expect(items.map((item) => item.id)).to.deep.equal([
        'approval:soonest',
        'approval:later',
        'approval:no-deadline',
      ]);
    });

    it('ignores requests that are no longer pending', () => {
      const items = derive({
        approvals: [
          {
            id: 'approval-4',
            tool_name: 'shell.run',
            status: 'approved',
            requested_at: minutesAgo(5),
          },
        ],
      });

      expect(items).to.have.length(0);
    });
  });

  describe('agents', () => {
    it('reports a failed live check', () => {
      const items = derive({
        agents: [agentFixture({ live_validation_status: 'failed' })],
      });

      expect(items).to.have.length(1);
      expect(items[0].kind).to.equal('agent');
      expect(items[0].severity).to.equal('warning');
      expect(items[0].title).to.equal('Hermes');
      expect(items[0].detail).to.equal('Live check failed');
      expect(items[0].href).to.equal('/console/agents/agent-1');
    });

    it('joins every reason for one agent with a middle dot', () => {
      const items = derive({
        agents: [
          agentFixture({
            live_validation_status: 'failed',
            onboarding_state: 'incomplete',
          }),
        ],
        sessions: [sessionFixture({ failed_requests: 2 })],
      });

      expect(items).to.have.length(1);
      expect(items[0].detail).to.equal(
        'Live check failed · Not connected · 2 failed requests in last session'
      );
    });

    it('counts failures from the latest session only', () => {
      const items = derive({
        agents: [agentFixture()],
        sessions: [
          sessionFixture({
            id: 'older',
            last_activity_at: minutesAgo(600),
            failed_requests: 9,
          }),
          sessionFixture({
            id: 'newest',
            last_activity_at: minutesAgo(2),
            failed_requests: 1,
          }),
        ],
      });

      expect(items[0].detail).to.equal('1 failed request in last session');
    });

    it('matches sessions whose principal id is suffixed from the agent source id', () => {
      const items = derive({
        agents: [agentFixture()],
        sessions: [
          sessionFixture({
            runtime_principal_id: 'hermes-principal:2',
            session_source_id: 'hermes-principal:2',
            failed_requests: 3,
          }),
        ],
      });

      expect(items[0].detail).to.contain('3 failed requests in last session');
    });

    it('skips suspended and decommissioned agents', () => {
      const items = derive({
        agents: [
          agentFixture({
            id: 'agent-suspended',
            lifecycle_state: 'suspended',
            live_validation_status: 'failed',
          }),
          agentFixture({
            id: 'agent-gone',
            lifecycle_state: 'decommissioned',
            onboarding_state: 'incomplete',
          }),
        ],
      });

      expect(items).to.have.length(0);
    });

    it('stays quiet for a healthy agent', () => {
      const items = derive({
        agents: [agentFixture()],
        sessions: [sessionFixture()],
      });

      expect(items).to.have.length(0);
    });
  });

  describe('flows', () => {
    it('emits one item for a single failed execution inside the 7 day window', () => {
      const items = derive({
        executions: [
          {
            id: 'exec-1',
            flow_name: 'Pull Request Reviewer',
            status: 'FAILED',
            start_time: minutesAgo(90),
            end_time: minutesAgo(88),
          },
        ],
      });

      expect(items).to.have.length(1);
      expect(items[0].kind).to.equal('flow');
      expect(items[0].title).to.equal('Pull Request Reviewer');
      expect(items[0].detail).to.equal('Failed · 1h ago · 2m 0s');
      expect(items[0].href).to.equal('/console/flows/executions/exec-1');
    });

    it('groups repeated failures of one flow into a single counted row', () => {
      const items = derive({
        executions: [
          {
            id: 'exec-1',
            flow_id: 'flow-1',
            flow_name: 'Pull Request Reviewer',
            status: 'FAILED',
            start_time: daysAgo(2),
            end_time: minutesAgo(2 * 24 * 60 - 1),
          },
          {
            id: 'exec-2',
            flow_id: 'flow-1',
            flow_name: 'Pull Request Reviewer',
            status: 'FAILED',
            start_time: daysAgo(3),
          },
          {
            id: 'exec-3',
            flow_id: 'flow-2',
            flow_name: 'Merge Request Reviewer',
            status: 'FAILED',
            start_time: daysAgo(1),
          },
        ],
      });

      expect(items).to.have.length(2);
      const reviewer = items.find(
        (item) => item.title === 'Pull Request Reviewer'
      )!;
      expect(reviewer.id).to.equal('flow:flow-1');
      expect(reviewer.detail).to.equal(
        '2 failed runs in 3d · latest 2d ago · 1m 0s'
      );
      expect(reviewer.href).to.equal(
        '/console/flows/executions?flow_id=flow-1&status=FAILED'
      );

      const merge = items.find(
        (item) => item.title === 'Merge Request Reviewer'
      )!;
      expect(merge.href).to.equal('/console/flows/executions/exec-3');
    });

    it('says what a count of failures is made of', () => {
      const items = derive({
        executions: [
          {
            id: 'exec-1',
            flow_id: 'flow-1',
            flow_name: 'Pull Request Reviewer',
            status: 'FAILED',
            start_time: daysAgo(2),
            end_time: minutesAgo(2 * 24 * 60 - 1),
            failure_category: 'model_transient',
          },
          {
            id: 'exec-2',
            flow_id: 'flow-1',
            flow_name: 'Pull Request Reviewer',
            status: 'FAILED',
            start_time: daysAgo(3),
            failure_category: 'model_transient',
          },
          {
            id: 'exec-3',
            flow_id: 'flow-1',
            flow_name: 'Pull Request Reviewer',
            status: 'FAILED',
            start_time: daysAgo(4),
            failure_category: 'no_confirmation',
          },
        ],
      });

      expect(items[0].detail).to.equal(
        '3 failed: 2 model transient, 1 no confirmation · latest 2d ago · 1m 0s'
      );
      expect(
        items[0].evidence?.failedRuns?.map((run) => run.failureCategory)
      ).to.deep.equal([
        'model_transient',
        'model_transient',
        'no_confirmation',
      ]);
    });

    it('names the category of a single failure without counting it', () => {
      const items = derive({
        executions: [
          {
            id: 'exec-1',
            flow_name: 'Pull Request Reviewer',
            status: 'FAILED',
            start_time: minutesAgo(90),
            end_time: minutesAgo(88),
            failure_category: 'runner_conflict',
          },
        ],
      });

      expect(items[0].detail).to.equal(
        'Failed: runner conflict · 1h ago · 2m 0s'
      );
    });

    it('keeps the old wording when the server does not categorise', () => {
      const items = derive({
        executions: [
          {
            id: 'exec-1',
            flow_id: 'flow-1',
            flow_name: 'Pull Request Reviewer',
            status: 'FAILED',
            start_time: daysAgo(2),
            end_time: minutesAgo(2 * 24 * 60 - 1),
          },
          {
            id: 'exec-2',
            flow_id: 'flow-1',
            flow_name: 'Pull Request Reviewer',
            status: 'FAILED',
            start_time: daysAgo(3),
          },
        ],
      });

      expect(items[0].detail).to.equal(
        '2 failed runs in 3d · latest 2d ago · 1m 0s'
      );
      expect(
        items[0].evidence?.failedRuns?.every(
          (run) => run.failureCategory === null
        )
      ).to.be.true;
    });

    it('ignores succeeded runs and anything older than 7 days', () => {
      const items = derive({
        executions: [
          {
            id: 'exec-ok',
            flow_name: 'Nightly',
            status: 'SUCCEEDED',
            start_time: minutesAgo(30),
          },
          {
            id: 'exec-old',
            flow_name: 'Nightly',
            status: 'FAILED',
            start_time: daysAgo(8),
          },
        ],
      });

      expect(items).to.have.length(0);
    });
  });

  describe('models', () => {
    it('groups gateway failures by model alias', () => {
      const items = derive({
        gatewayFailures: [
          failureFixture({ api_usage_id: 'u1', timestamp: minutesAgo(30) }),
          failureFixture({ api_usage_id: 'u2', timestamp: minutesAgo(5) }),
        ],
      });

      expect(items).to.have.length(1);
      expect(items[0].id).to.equal('model:deepseek/deepseek-v4-pro');
      expect(items[0].detail).to.equal('2 failed requests · last 5m ago');
      expect(items[0].href).to.equal('/console/ai-models');
      expect(items[0].at).to.equal(minutesAgo(5));
    });

    it('deep links to the model when the id is known and falls back to the provider name', () => {
      const items = derive({
        gatewayFailures: [
          failureFixture({ ai_model_id: 'model-9' }),
          failureFixture({
            api_usage_id: 'u3',
            model_alias: null,
            provider_name: 'openai',
          }),
        ],
      });

      const byId = new Map(items.map((item) => [item.id, item]));
      expect(byId.get('model:deepseek/deepseek-v4-pro')?.href).to.equal(
        '/console/ai-models/model-9'
      );
      expect(byId.get('model:openai')).to.exist;
    });

    it('ignores successful interactions', () => {
      const items = derive({
        gatewayFailures: [failureFixture({ outcome: 'success' })],
      });

      expect(items).to.have.length(0);
    });
  });

  describe('budgets', () => {
    const policy = (overrides: Record<string, unknown> = {}): any => ({
      id: 'policy-1',
      subject_type: 'global',
      subject_id: null,
      model_alias: null,
      period: 'monthly',
      hard_limit_usd: 300,
      soft_limit_usd: 200,
      notify_on_soft: true,
      notify_on_hard: true,
      notification_user_ids: null,
      notification_team_ids: null,
      notification_emails: null,
      ...overrides,
    });

    it('is critical at or over the hard limit', () => {
      const items = derive({
        budgetPolicies: [policy({ current_spend_usd: 300 })],
      });

      expect(items).to.have.length(1);
      expect(items[0].severity).to.equal('critical');
      expect(items[0].title).to.equal('Global · monthly');
      expect(items[0].detail).to.equal(
        'Hard limit reached ($300.00 / $300.00)'
      );
      expect(items[0].href).to.equal('/console/attention#budgets');
      expect(items[0].action).to.deep.equal({
        label: 'Configure limits',
        event: 'configure-limits',
      });
    });

    it('is a warning between soft and hard', () => {
      const items = derive({
        budgetPolicies: [policy({ current_spend_usd: 220 })],
      });

      expect(items[0].severity).to.equal('warning');
      expect(items[0].detail).to.equal(
        'Soft limit exceeded ($220.00 / $200.00)'
      );
    });

    it('stays quiet under the soft limit and without a spend figure', () => {
      const items = derive({
        budgetPolicies: [
          policy({ current_spend_usd: 12 }),
          policy({ id: 'policy-2', current_spend_usd: null }),
        ],
      });

      expect(items).to.have.length(0);
    });

    it('names the model scope for model policies', () => {
      const items = derive({
        budgetPolicies: [
          policy({
            subject_type: 'ai_model',
            subject_id: 'model-1',
            model_alias: 'gpt-5.4',
            period: 'daily',
            current_spend_usd: 400,
          }),
        ],
      });

      expect(items[0].title).to.equal('gpt-5.4 · daily');
    });
  });

  describe('pricing', () => {
    const summary = (overrides: Record<string, unknown> = {}): any => ({
      period_start: daysAgo(30),
      period_end: NOW.toISOString(),
      total_requests: 10,
      successful_requests: 10,
      failed_requests: 0,
      token_usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 },
      estimated_cost: 1,
      budget: {
        monthly_limit_usd: null,
        soft_limit_usd: null,
        current_spend_usd: 0,
        soft_limit_exceeded: false,
        hard_limit_exceeded: false,
      },
      requests_by_day: [],
      usage_by_model: [],
      usage_by_flow: [],
      usage_by_session: [],
      ...overrides,
    });

    it('flags a catalog older than 14 days', () => {
      const items = derive({
        usageSummary: summary({
          price_catalog: { fetched_at: daysAgo(30), model_count: 120 },
        }),
      });

      expect(items).to.have.length(1);
      expect(items[0].kind).to.equal('pricing');
      expect(items[0].title).to.equal('Price catalog');
      expect(items[0].detail).to.contain('Price catalog stale since');
      expect(items[0].action).to.deep.equal({
        label: 'Update prices',
        href: '/console/cost/spend?panel=pricing',
      });
    });

    // Staging shape: `price_catalog` is null, so nothing can be costed at all.
    it('names the missing catalog rather than counting unpriced requests', () => {
      const items = derive({
        usageSummary: summary({
          price_catalog: { fetched_at: null, model_count: 0 },
          unpriced_requests: 4,
        }),
      });

      expect(items).to.have.length(1);
      expect(items[0].title).to.equal('No price catalog loaded');
      expect(items[0].detail).to.equal(
        'Estimated spend is missing for 4 requests because no provider price list is loaded.'
      );
      expect(items[0].evidence?.catalogMissing).to.equal(true);
    });

    // The count alone ("336 requests unpriced") is not actionable: the row has
    // to say which models have no price.
    it('lists the models a loaded catalog cannot price', () => {
      const items = derive({
        usageSummary: summary({
          price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
          unpriced_requests: 2161,
          usage_by_model: [
            {
              ai_model_id: 'model-1',
              model_alias: 'openrouter/stealth/ox-alpha',
              provider_name: 'openrouter',
              request_count: 2134,
              token_usage: {
                prompt_tokens: 1,
                completion_tokens: 1,
                total_tokens: 900,
              },
              estimated_cost: 0,
              last_request_at: minutesAgo(10),
            },
            {
              ai_model_id: null,
              model_alias: 'zai/glm-5-3-turbo',
              provider_name: 'zai',
              request_count: 27,
              token_usage: {
                prompt_tokens: 1,
                completion_tokens: 1,
                total_tokens: 40,
              },
              estimated_cost: 0,
              last_request_at: minutesAgo(90),
            },
            {
              ai_model_id: 'model-3',
              model_alias: 'anthropic/claude-4-opus',
              provider_name: 'anthropic',
              request_count: 500,
              token_usage: {
                prompt_tokens: 1,
                completion_tokens: 1,
                total_tokens: 80,
              },
              estimated_cost: 12.5,
              last_request_at: minutesAgo(5),
            },
          ],
        }),
      });

      expect(items).to.have.length(1);
      expect(items[0].title).to.equal('2 models without a price');
      const unpriced = items[0].evidence?.unpricedModels || [];
      expect(unpriced.map((model) => model.alias)).to.eql([
        'openrouter/stealth/ox-alpha',
        'zai/glm-5-3-turbo',
      ]);
      expect(unpriced[0].aiModelId).to.equal('model-1');
      expect(unpriced[0].requests).to.equal(2134);
    });

    // Wave 8: the server now separates "no price" from "priced at zero", so a
    // model that is genuinely free stops being reported as unpriced.
    it('counts only models with unpriced requests when the server says so', () => {
      const items = derive({
        usageSummary: summary({
          price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
          unpriced_requests: 30,
          usage_by_model: [
            {
              ai_model_id: 'model-1',
              model_alias: 'openrouter/stealth/ox-alpha',
              provider_name: 'openrouter',
              request_count: 30,
              token_usage: {
                prompt_tokens: 1,
                completion_tokens: 1,
                total_tokens: 900,
              },
              estimated_cost: 0,
              unpriced_request_count: 30,
              zero_priced_request_count: 0,
              last_request_at: minutesAgo(10),
            },
            {
              ai_model_id: 'model-2',
              model_alias: 'local/qwen-3-coder',
              provider_name: 'ollama',
              request_count: 12,
              token_usage: {
                prompt_tokens: 1,
                completion_tokens: 1,
                total_tokens: 40,
              },
              estimated_cost: 0,
              unpriced_request_count: 0,
              zero_priced_request_count: 12,
              last_request_at: minutesAgo(20),
            },
          ],
        }),
      });

      const unpriced = items.find((item) => item.id === 'pricing:catalog');
      expect(unpriced?.title).to.equal('1 model without a price');
      expect(
        (unpriced?.evidence?.unpricedModels || []).map((model) => model.alias)
      ).to.eql(['openrouter/stealth/ox-alpha']);
    });

    it('does not turn a cancellation-only subtotal into a pricing issue', () => {
      for (const counts of [
        {},
        { unpriced_request_count: 0, zero_priced_request_count: 0 },
      ]) {
        const items = derive({
          usageSummary: summary({
            price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
            unpriced_requests: 0,
            usage_by_model: [
              {
                ai_model_id: null,
                model_alias: 'example',
                provider_name: 'example',
                request_count: 1,
                estimated_cost: 0,
                failed_request_count: 1,
                token_usage: {
                  prompt_tokens: 10,
                  completion_tokens: 0,
                  total_tokens: 10,
                },
                last_request_at: minutesAgo(1),
                ...counts,
              },
            ],
          }),
        });
        expect(items.filter((item) => item.kind === 'pricing')).to.be.empty;
      }
    });

    it('leaves out a $0 model that was answered on its own', () => {
      const at = minutesAgo(20);
      const model = (alias: string) => ({
        ai_model_id: alias,
        model_alias: alias,
        provider_name: 'ollama',
        request_count: 12,
        token_usage: {
          prompt_tokens: 1,
          completion_tokens: 1,
          total_tokens: 40,
        },
        estimated_cost: 0,
        unpriced_request_count: 0,
        zero_priced_request_count: 4,
        zero_price_item_id: `answer-of-${alias}`,
        last_request_at: at,
      });
      const titles = (fingerprint: string) =>
        derive({
          usageSummary: summary({
            price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
            unpriced_requests: 0,
            usage_by_model: [model('small'), model('large')],
          }),
          dismissals: [
            {
              item_id: 'answer-of-small',
              fingerprint,
              reason: 'expected',
              snooze_until: null,
              dismissed_at: at,
            } as never,
          ],
        }).map((item) => item.title);
      expect(titles('zero:small')).to.deep.equal(['1 model with $0 requests']);
      expect(titles('*')).to.deep.equal(['1 model with $0 requests']);
      expect(titles(`last:${at}`)).to.deep.equal(['1 model with $0 requests']);
      expect(titles(`last:${minutesAgo(30)}`)).to.deep.equal([
        '2 models with $0 requests',
      ]);
    });

    it('raises a low-tone question about models priced at $0', () => {
      const items = derive({
        usageSummary: summary({
          price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
          unpriced_requests: 0,
          usage_by_model: [
            {
              ai_model_id: 'model-2',
              model_alias: 'local/qwen-3-coder',
              provider_name: 'ollama',
              request_count: 12,
              token_usage: {
                prompt_tokens: 1,
                completion_tokens: 1,
                total_tokens: 40,
              },
              estimated_cost: 0,
              unpriced_request_count: 0,
              zero_priced_request_count: 4,
              last_request_at: minutesAgo(20),
            },
          ],
        }),
      });

      expect(items).to.have.length(1);
      expect(items[0].id).to.equal('pricing:zero-priced');
      expect(items[0].severity).to.equal('low');
      expect(items[0].title).to.equal('1 model with $0 requests');
      expect(items[0].detail).to.equal('Review recorded costs');
      expect(items[0].evidence?.zeroPricedModels?.[0].requests).to.equal(4);
      expect(items[0].quickDismiss).to.deep.equal({
        label: 'Expected',
        reason: 'expected',
      });
      expect(
        (items[0].evidence?.zeroPricedModels || []).map((model) => model.alias)
      ).to.eql(['local/qwen-3-coder']);
    });

    // Staging runs a server that predates the per-model counts.
    it('falls back to a zero cost when the server sends no unpriced count', () => {
      const items = derive({
        usageSummary: summary({
          price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
          unpriced_requests: 5,
          usage_by_model: [
            {
              ai_model_id: 'model-1',
              model_alias: 'openrouter/stealth/ox-alpha',
              provider_name: 'openrouter',
              request_count: 5,
              token_usage: {
                prompt_tokens: 1,
                completion_tokens: 1,
                total_tokens: 900,
              },
              estimated_cost: 0,
              last_request_at: minutesAgo(10),
            },
          ],
        }),
      });

      expect(items).to.have.length(1);
      expect(items[0].title).to.equal('1 model without a price');
    });

    // The staging account has priced ox-alpha at $0 since July and the
    // console kept asking for a price. An override is an answer.
    it('treats an override as a price, including one of $0', () => {
      const usageSummary = summary({
        price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
        unpriced_requests: 5,
        usage_by_model: [
          {
            ai_model_id: 'model-1',
            model_alias: 'openrouter/stealth/ox-alpha',
            provider_name: 'openrouter',
            request_count: 5,
            token_usage: {
              prompt_tokens: 1,
              completion_tokens: 1,
              total_tokens: 900,
            },
            estimated_cost: 0,
            last_request_at: minutesAgo(10),
          },
        ],
      });

      const zeroOverride = {
        model_alias: 'stealth/ox-alpha',
        ai_model_id: 'model-1',
        is_active: true,
        effective_from: daysAgo(30),
        effective_until: null,
      };
      expect(derive({ usageSummary, priceOverrides: [zeroOverride] })).to.eql(
        []
      );

      // An override that has been switched off, or has not started, or has
      // already ended, prices nothing.
      const inert = [
        { ...zeroOverride, is_active: false },
        { ...zeroOverride, effective_from: daysFromNow(3) },
        { ...zeroOverride, effective_until: daysAgo(1) },
      ];
      for (const override of inert) {
        const items = derive({ usageSummary, priceOverrides: [override] });
        expect(
          items.map((item) => item.title),
          JSON.stringify(override)
        ).to.eql(['1 model without a price']);
      }
    });

    it('matches an override on the alias the gateway reports', () => {
      const usageSummary = summary({
        price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
        unpriced_requests: 5,
        usage_by_model: [
          {
            ai_model_id: null,
            model_alias: 'openrouter/ox-alpha',
            provider_name: 'openrouter',
            request_count: 5,
            token_usage: {
              prompt_tokens: 1,
              completion_tokens: 1,
              total_tokens: 900,
            },
            estimated_cost: 0,
            last_request_at: minutesAgo(10),
          },
        ],
      });

      // The override names the model, the gateway prefixes the provider.
      expect(
        derive({
          usageSummary,
          priceOverrides: [{ model_alias: 'ox-alpha', is_active: true }],
        })
      ).to.eql([]);

      // A different model is a different model.
      expect(
        derive({
          usageSummary,
          priceOverrides: [{ model_alias: 'ox-beta', is_active: true }],
        }).map((item) => item.title)
      ).to.eql(['1 model without a price']);
    });

    // On a server that counts unpriced requests per model, the server knows
    // better than any guess the console can make from an override list.
    it('defers to the server count when the server sends one', () => {
      const items = derive({
        usageSummary: summary({
          price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
          unpriced_requests: 5,
          usage_by_model: [
            {
              ai_model_id: 'model-1',
              model_alias: 'stealth/ox-alpha',
              provider_name: 'openrouter',
              request_count: 5,
              token_usage: {
                prompt_tokens: 1,
                completion_tokens: 1,
                total_tokens: 900,
              },
              estimated_cost: 0,
              unpriced_request_count: 5,
              last_request_at: minutesAgo(10),
            },
          ],
        }),
        priceOverrides: [{ model_alias: 'stealth/ox-alpha', is_active: true }],
      });

      expect(items.map((item) => item.title)).to.eql([
        '1 model without a price',
      ]);
    });

    it('stays quiet for a fresh catalog with everything priced', () => {
      const items = derive({
        usageSummary: summary({
          price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
          unpriced_requests: 0,
        }),
      });

      expect(items).to.have.length(0);
    });

    /**
     * #848: a model can be unpriced on purpose (a local model, a flat-rate
     * subscription, a bill settled outside Preloop). Marking it expected on
     * the Models page has to quiet it here too, and stay quiet.
     */
    describe('models marked unpriced-by-design', () => {
      const twoUnpricedModels = (requests = 30) =>
        summary({
          price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
          unpriced_requests: requests + 12,
          usage_by_model: [
            {
              ai_model_id: 'model-1',
              model_alias: 'openrouter/stealth/ox-alpha',
              provider_name: 'openrouter',
              request_count: requests,
              token_usage: {
                prompt_tokens: 1,
                completion_tokens: 1,
                total_tokens: 900,
              },
              estimated_cost: 0,
              unpriced_request_count: requests,
              zero_priced_request_count: 0,
              last_request_at: minutesAgo(10),
            },
            {
              ai_model_id: 'model-2',
              model_alias: 'local/qwen-3-coder',
              provider_name: 'ollama',
              request_count: 12,
              token_usage: {
                prompt_tokens: 1,
                completion_tokens: 1,
                total_tokens: 40,
              },
              estimated_cost: 0,
              unpriced_request_count: 12,
              zero_priced_request_count: 0,
              last_request_at: minutesAgo(20),
            },
          ],
        });

      const unpricedMarker = (
        alias: string,
        overrides: Record<string, unknown> = {}
      ): any => ({
        id: `dismissal-${alias}`,
        item_id: `model-unpriced:${alias}`,
        fingerprint: `unpriced:${alias}`,
        reason: 'expected',
        snooze_until: null,
        dismissed_by_user_id: 'user-1',
        dismissed_by_username: 'Jane Doe',
        created_at: daysAgo(1),
        ...overrides,
      });

      it('counts and lists only the models nobody has marked', () => {
        const items = derive({
          usageSummary: twoUnpricedModels(),
          dismissals: [unpricedMarker('local/qwen-3-coder')],
        });

        const catalog = items.find((item) => item.id === 'pricing:catalog')!;
        expect(catalog.title).to.equal('1 model without a price');
        expect(
          (catalog.evidence?.unpricedModels || []).map((model) => model.alias)
        ).to.eql(['openrouter/stealth/ox-alpha']);
        // The count follows the list: the marked model's requests are not
        // somebody's problem any more.
        expect(catalog.detail).to.contain('30 requests unpriced');
        expect(catalog.evidence?.unpricedRequests).to.equal(30);
      });

      it('says what clears an unpriced model for good', () => {
        const items = derive({ usageSummary: twoUnpricedModels() });

        const catalog = items.find((item) => item.id === 'pricing:catalog')!;
        expect(catalog.detail).to.contain('Set a price on the model');
        expect(catalog.detail).to.contain('Apply to past usage');
      });

      // Servers older than wave 8 send no `unpriced_request_count`, so both
      // the list and the count fall back to "priced at all?". A marked model
      // that turns out to be priced must not take its whole request count out
      // of a total the list never counted it in.
      it('does not swallow the count for a marked model that is priced', () => {
        const items = derive({
          usageSummary: summary({
            price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
            unpriced_requests: 12,
            usage_by_model: [
              {
                ai_model_id: 'model-1',
                model_alias: 'openrouter/stealth/ox-alpha',
                provider_name: 'openrouter',
                request_count: 400,
                token_usage: {
                  prompt_tokens: 1,
                  completion_tokens: 1,
                  total_tokens: 900,
                },
                estimated_cost: 8.25,
                zero_priced_request_count: 0,
                last_request_at: minutesAgo(10),
              },
              {
                ai_model_id: 'model-2',
                model_alias: 'local/qwen-3-coder',
                provider_name: 'ollama',
                request_count: 12,
                token_usage: {
                  prompt_tokens: 1,
                  completion_tokens: 1,
                  total_tokens: 40,
                },
                estimated_cost: 0,
                zero_priced_request_count: 0,
                last_request_at: minutesAgo(20),
              },
            ],
          }),
          dismissals: [unpricedMarker('openrouter/stealth/ox-alpha')],
        });

        const catalog = items.find((item) => item.id === 'pricing:catalog')!;
        expect(
          (catalog.evidence?.unpricedModels || []).map((model) => model.alias)
        ).to.eql(['local/qwen-3-coder']);
        expect(catalog.evidence?.unpricedRequests).to.equal(12);
        expect(catalog.detail).to.contain('12 requests unpriced');
      });

      it('emits no item at all once every unpriced model is marked', () => {
        const items = derive({
          usageSummary: twoUnpricedModels(),
          dismissals: [
            unpricedMarker('local/qwen-3-coder'),
            unpricedMarker('openrouter/stealth/ox-alpha'),
          ],
        });

        expect(items.find((item) => item.id === 'pricing:catalog')).to.equal(
          undefined
        );
      });

      // The opposite of a failure marker: the fingerprint carries no
      // timestamp, so more unpriced traffic never resurfaces the model.
      it('keeps a marked model out however many new requests arrive', () => {
        const items = derive({
          usageSummary: twoUnpricedModels(9000),
          dismissals: [
            unpricedMarker('local/qwen-3-coder'),
            unpricedMarker('openrouter/stealth/ox-alpha', {
              item_id: 'model-unpriced:openrouter/stealth/ox-alpha',
              fingerprint: 'unpriced:openrouter/stealth/ox-alpha',
            }),
          ],
        });

        expect(items.find((item) => item.id === 'pricing:catalog')).to.equal(
          undefined
        );
      });

      it('brings the model back when its snooze has run out', () => {
        const items = derive({
          usageSummary: twoUnpricedModels(),
          dismissals: [
            unpricedMarker('local/qwen-3-coder', {
              reason: 'snoozed',
              snooze_until: daysAgo(1),
            }),
            unpricedMarker('openrouter/stealth/ox-alpha'),
          ],
        });

        const catalog = items.find((item) => item.id === 'pricing:catalog')!;
        expect(catalog.title).to.equal('1 model without a price');
        expect(
          (catalog.evidence?.unpricedModels || []).map((model) => model.alias)
        ).to.eql(['local/qwen-3-coder']);
      });

      // A failure marker is a claim about failures, not about prices.
      it('ignores the model failure marker for the same alias', () => {
        const items = derive({
          usageSummary: twoUnpricedModels(),
          dismissals: [
            unpricedMarker('local/qwen-3-coder', {
              item_id: 'model:local/qwen-3-coder',
              fingerprint: `last:${minutesAgo(20)}`,
              reason: 'fixed',
            }),
          ],
        });

        expect(
          items.find((item) => item.id === 'pricing:catalog')?.title
        ).to.equal('2 models without a price');
      });

      // Non-goal: the account-level "no catalog at all" item is not something
      // one model's marker can answer.
      it('leaves the missing-catalog item counting every model', () => {
        const items = derive({
          usageSummary: summary({
            price_catalog: { fetched_at: null, model_count: 0 },
            unpriced_requests: 4,
            usage_by_model: [
              {
                ai_model_id: 'model-2',
                model_alias: 'local/qwen-3-coder',
                provider_name: 'ollama',
                request_count: 4,
                token_usage: {
                  prompt_tokens: 1,
                  completion_tokens: 1,
                  total_tokens: 40,
                },
                estimated_cost: 0,
                unpriced_request_count: 4,
                zero_priced_request_count: 0,
                last_request_at: minutesAgo(20),
              },
            ],
          }),
          dismissals: [unpricedMarker('local/qwen-3-coder')],
        });

        const catalog = items.find((item) => item.id === 'pricing:catalog')!;
        expect(catalog.title).to.equal('No price catalog loaded');
        expect(catalog.detail).to.equal(
          'Estimated spend is missing for 4 requests because no provider price list is loaded.'
        );
        expect(
          (catalog.evidence?.unpricedModels || []).map((model) => model.alias)
        ).to.eql(['local/qwen-3-coder']);
      });

      // Two adjacent items, two different questions.
      it('leaves the zero-priced item alone', () => {
        const items = derive({
          usageSummary: summary({
            price_catalog: { fetched_at: daysAgo(1), model_count: 120 },
            unpriced_requests: 12,
            usage_by_model: [
              {
                ai_model_id: 'model-2',
                model_alias: 'local/qwen-3-coder',
                provider_name: 'ollama',
                request_count: 12,
                token_usage: {
                  prompt_tokens: 1,
                  completion_tokens: 1,
                  total_tokens: 40,
                },
                estimated_cost: 0,
                unpriced_request_count: 12,
                zero_priced_request_count: 0,
                last_request_at: minutesAgo(20),
              },
              {
                ai_model_id: 'model-3',
                model_alias: 'promo/free-tier',
                provider_name: 'promo',
                request_count: 6,
                token_usage: {
                  prompt_tokens: 1,
                  completion_tokens: 1,
                  total_tokens: 20,
                },
                estimated_cost: 0,
                unpriced_request_count: 0,
                zero_priced_request_count: 6,
                last_request_at: minutesAgo(30),
              },
            ],
          }),
          dismissals: [unpricedMarker('local/qwen-3-coder')],
        });

        expect(items.map((item) => item.id)).to.eql(['pricing:zero-priced']);
      });
    });
  });

  describe('evidence', () => {
    it('carries the failed runs and the most common error behind a flow count', () => {
      const items = derive({
        executions: [
          {
            id: 'run-3',
            flow_id: 'flow-1',
            flow_name: 'Nightly Sync',
            status: 'FAILED',
            start_time: minutesAgo(30),
            end_time: minutesAgo(29),
            error_message:
              'Failed to start agent Job: (409) Conflict\n  at runner.py:88',
          },
          {
            id: 'run-2',
            flow_id: 'flow-1',
            flow_name: 'Nightly Sync',
            status: 'FAILED',
            start_time: minutesAgo(90),
            error_message: 'Failed to start agent Job: (409) Conflict',
          },
          {
            id: 'run-1',
            flow_id: 'flow-1',
            flow_name: 'Nightly Sync',
            status: 'FAILED',
            start_time: minutesAgo(200),
            error_message: 'Timed out waiting for tool response',
          },
        ],
      });

      const runs = items[0].evidence?.failedRuns || [];
      expect(runs.map((run) => run.id)).to.eql(['run-3', 'run-2', 'run-1']);
      // Only the first line: stack traces belong in the title attribute.
      expect(runs[0].errorMessage).to.contain('(409) Conflict');
      expect(items[0].evidence?.mostCommonError).to.deep.equal({
        message: 'Failed to start agent Job: (409) Conflict',
        count: 2,
        total: 3,
      });
      expect(items[0].fingerprint).to.equal('run:run-3');
    });

    it('gives an unconnected CLI agent a sentence and the command that fixes it', () => {
      const items = derive({
        agents: [
          agentFixture({
            display_name: 'Researcher',
            agent_kind: 'claude_code',
            onboarding_state: 'incomplete',
          }),
        ],
      });

      const reasons = items[0].evidence?.agentReasons || [];
      expect(reasons).to.have.length(1);
      expect(reasons[0].text).to.contain('Onboarding never completed');
      expect(reasons[0].command).to.equal(
        "preloop agents onboard 'Researcher'"
      );
      expect(reasons[0].action).to.deep.equal({
        label: 'Open agent',
        href: '/console/agents/agent-1',
      });
    });

    it('quotes a display name so the copied command cannot run anything else', () => {
      const items = derive({
        agents: [
          agentFixture({
            display_name: `Researcher'; rm -rf / #`,
            agent_kind: 'claude_code',
            onboarding_state: 'incomplete',
          }),
        ],
      });

      const reasons = items[0].evidence?.agentReasons || [];
      expect(reasons[0].command).to.equal(
        `preloop agents onboard 'Researcher'\\''; rm -rf / #'`
      );
    });

    it('tells a custom agent to start or remove it, with no CLI command', () => {
      const items = derive({
        agents: [
          agentFixture({
            id: 'agent-7',
            display_name: 'Researcher',
            agent_kind: 'custom',
            onboarding_state: 'incomplete',
          }),
        ],
      });

      const reasons = items[0].evidence?.agentReasons || [];
      expect(reasons).to.have.length(1);
      expect(reasons[0].text).to.equal(
        'Custom agents are started by you. Start it where it runs, remove it if it is gone, or dismiss this if it is expected.'
      );
      expect(reasons[0].command).to.equal(undefined);
      expect(reasons[0].action).to.deep.equal({
        label: 'Open agent',
        href: '/console/agents/agent-7',
      });
      expect(reasons[0].removeAgent).to.deep.equal({
        id: 'agent-7',
        name: 'Researcher',
      });
    });

    it('treats an unknown agent kind as not CLI onboardable', () => {
      const items = derive({
        agents: [
          agentFixture({
            display_name: 'LangGraph Researcher',
            agent_kind: 'langgraph',
            onboarding_state: 'incomplete',
          }),
        ],
      });

      const reasons = items[0].evidence?.agentReasons || [];
      expect(reasons[0].command).to.equal(undefined);
      expect(reasons[0].removeAgent?.name).to.equal('LangGraph Researcher');
    });

    it('keeps the last five gateway failures for a model', () => {
      const items = derive({
        gatewayFailures: Array.from({ length: 7 }, (_, index) =>
          failureFixture({
            api_usage_id: `usage-${index}`,
            timestamp: minutesAgo(index + 1),
            excerpt: `boom ${index}`,
            runtime_session_id: 'session-9',
          })
        ),
      });

      const failures = items[0].evidence?.modelFailures || [];
      expect(failures).to.have.length(5);
      expect(failures[0].excerpt).to.equal('boom 0');
      expect(failures[0].statusCode).to.equal(500);
      expect(failures[0].sessionId).to.equal('session-9');
    });
  });

  describe('dismissals', () => {
    const flowInputs: AttentionInputs = {
      executions: [
        {
          id: 'run-9',
          flow_id: 'flow-1',
          flow_name: 'Nightly Sync',
          status: 'FAILED',
          start_time: minutesAgo(30),
          error_message: 'boom',
        },
      ],
    };

    it('hides an item whose fingerprint still matches its dismissal', () => {
      const result = deriveAttentionItems({
        now: NOW,
        ...flowInputs,
        dismissals: [
          {
            item_id: 'flow:flow-1',
            fingerprint: 'run:run-9',
            reason: 'expected',
            created_at: minutesAgo(10),
          },
        ],
      });

      expect(result.items).to.have.length(0);
      expect(result.dismissed).to.have.length(1);
      expect(result.dismissed[0].item.id).to.equal('flow:flow-1');
      expect(result.dismissed[0].dismissal.reason).to.equal('expected');
    });

    it('brings the item back when the fingerprint changes', () => {
      const result = deriveAttentionItems({
        now: NOW,
        ...flowInputs,
        dismissals: [
          {
            item_id: 'flow:flow-1',
            fingerprint: 'run:run-8',
            reason: 'expected',
          },
        ],
      });

      expect(result.items.map((item) => item.id)).to.eql(['flow:flow-1']);
      expect(result.dismissed).to.have.length(0);
    });

    it('ignores a snooze that has run out', () => {
      const result = deriveAttentionItems({
        now: NOW,
        ...flowInputs,
        dismissals: [
          {
            item_id: 'flow:flow-1',
            fingerprint: 'run:run-9',
            reason: 'snoozed',
            snooze_until: minutesAgo(1),
          },
        ],
      });

      expect(result.items).to.have.length(1);
    });

    it('honours a snooze that is still running', () => {
      const result = deriveAttentionItems({
        now: NOW,
        ...flowInputs,
        dismissals: [
          {
            item_id: 'flow:flow-1',
            fingerprint: 'run:run-9',
            reason: 'snoozed',
            snooze_until: new Date(NOW.getTime() + 3 * 86400000).toISOString(),
          },
        ],
      });

      expect(result.items).to.have.length(0);
      expect(result.dismissed).to.have.length(1);
    });

    it('never hides an approval, even with a matching dismissal', () => {
      const approvals = [
        {
          id: 'approval-1',
          tool_name: 'refund_order',
          requested_at: minutesAgo(5),
        },
      ];
      const [item] = deriveAttentionItems({ now: NOW, approvals }).items;
      expect(item.dismissable).to.equal(false);

      const result = deriveAttentionItems({
        now: NOW,
        approvals,
        dismissals: [
          {
            item_id: item.id,
            fingerprint: item.fingerprint,
            reason: 'expected',
          },
        ],
      });

      expect(result.items).to.have.length(1);
    });

    it('fingerprints an agent by its onboarding and validation state', () => {
      const [item] = deriveAttentionItems({
        now: NOW,
        agents: [
          agentFixture({
            onboarding_state: 'incomplete',
            live_validation_status: 'failed',
            last_validated_at: '2026-08-01T00:00:00Z',
          }),
        ],
      }).items;

      expect(item.fingerprint).to.equal(
        'incomplete|failed|2026-08-01T00:00:00Z|none:0'
      );
    });

    it('fingerprints an agent by its latest session failures', () => {
      const agent = agentFixture({
        onboarding_state: 'fully_onboarded',
        live_validation_status: 'passed',
        last_validated_at: '2026-08-01T00:00:00Z',
      });
      const [first] = deriveAttentionItems({
        now: NOW,
        agents: [agent],
        sessions: [
          sessionFixture({
            id: 'session-1',
            failed_requests: 2,
            started_at: minutesAgo(90),
            last_activity_at: minutesAgo(80),
          }),
        ],
      }).items;

      expect(first.fingerprint).to.equal(
        'fully_onboarded|passed|2026-08-01T00:00:00Z|session-1:2'
      );

      // Same agent, same onboarding and validation state, but a newer session
      // that failed: the fingerprint moves, so a dismissed item comes back.
      const [second] = deriveAttentionItems({
        now: NOW,
        agents: [agent],
        sessions: [
          sessionFixture({
            id: 'session-1',
            failed_requests: 2,
            started_at: minutesAgo(90),
            last_activity_at: minutesAgo(80),
          }),
          sessionFixture({
            id: 'session-2',
            failed_requests: 5,
            started_at: minutesAgo(20),
            last_activity_at: minutesAgo(5),
          }),
        ],
      }).items;

      expect(second.fingerprint).to.equal(
        'fully_onboarded|passed|2026-08-01T00:00:00Z|session-2:5'
      );
      expect(second.fingerprint).to.not.equal(first.fingerprint);
    });
  });

  it('sorts critical items first, then most recent, nulls last', () => {
    const items = derive({
      approvals: [
        { id: 'a-old', tool_name: 'old', requested_at: minutesAgo(120) },
        { id: 'a-new', tool_name: 'new', requested_at: minutesAgo(2) },
      ],
      gatewayFailures: [failureFixture({ timestamp: minutesAgo(1) })],
      budgetPolicies: [
        {
          id: 'policy-soft',
          subject_type: 'global',
          subject_id: null,
          model_alias: null,
          period: 'weekly',
          hard_limit_usd: null,
          soft_limit_usd: 10,
          current_spend_usd: 20,
          notify_on_soft: false,
          notify_on_hard: false,
          notification_user_ids: null,
          notification_team_ids: null,
          notification_emails: null,
        } as any,
      ],
    });

    expect(items.map((item) => item.id)).to.deep.equal([
      'approval:a-new',
      'approval:a-old',
      'model:deepseek/deepseek-v4-pro',
      'budget:policy-soft',
    ]);
  });

  it('returns an empty list when nothing is wrong', () => {
    expect(derive({})).to.deep.equal([]);
  });
});

describe('groupAttentionItems', () => {
  it('groups by kind in section order and omits empty kinds', () => {
    const items = derive({
      approvals: [
        { id: 'a1', tool_name: 'shell.run', requested_at: minutesAgo(3) },
      ],
      agents: [agentFixture({ onboarding_state: 'incomplete' })],
      gatewayFailures: [failureFixture()],
    });

    const grouped = groupAttentionItems(items);
    expect(Array.from(grouped.keys())).to.deep.equal([
      'approval',
      'agent',
      'model',
    ]);
    expect(grouped.get('approval')).to.have.length(1);
    expect(grouped.get('flow')).to.equal(undefined);
  });
});

describe('ATTENTION_KIND_META', () => {
  it('describes every kind in the section order', () => {
    for (const kind of ATTENTION_KIND_ORDER) {
      const meta = ATTENTION_KIND_META[kind];
      expect(meta.label, kind).to.be.a('string');
      expect(meta.plural, kind).to.be.a('string');
      expect(meta.icon, kind).to.be.a('string');
      expect(meta.sectionHref, kind).to.contain('/console');
    }
  });

  it('builds singular and plural chip labels', () => {
    expect(attentionKindChipLabel('approval', 2)).to.equal('2 approvals');
    expect(attentionKindChipLabel('agent', 1)).to.equal('1 agent');
    expect(attentionKindChipLabel('flow', 0)).to.equal('0 flows');
    // Nouns a reader can say: no lowercase acronym, no bare adjective (U-05).
    expect(attentionKindChipLabel('mcp', 4)).to.equal('4 MCP routes to review');
    expect(attentionKindChipLabel('mcp', 1)).to.equal('1 MCP route to review');
    expect(attentionKindChipLabel('pricing', 1)).to.equal('1 pricing question');
    expect(attentionKindChipLabel('pricing', 2)).to.equal(
      '2 pricing questions'
    );
  });
});

describe('errorHeadline', () => {
  it('prefers a terminal cause over startup and recovery notices', () => {
    expect(
      errorHeadline(
        'PRELOOP_STREAM_IDLE_TIMEOUT_SECONDS=600\n' +
          'Wrote git recovery artifacts under /workspace/evidence\n' +
          'ERROR: wire_api = "chat" is no longer supported'
      )
    ).to.equal('ERROR: wire_api = "chat" is no longer supported');
    expect(
      errorHeadline(
        'Wrote git recovery artifacts under /workspace/evidence\n' +
          'Verification failed: git-diff-check: trailing whitespace at example.pm:17'
      )
    ).to.equal(
      'Verification failed: git-diff-check: trailing whitespace at example.pm:17'
    );
  });
  it('drops a logfmt prefix from the line it shows', () => {
    expect(
      errorHeadline(
        'timestamp=2026-09-03T19:32:45.726Z level=error Failed to start agent Job: (409)'
      )
    ).to.equal('Failed to start agent Job: (409)');
    expect(errorHeadline('level="ERROR" Read timed out')).to.equal(
      'Read timed out'
    );
  });

  it('skips a line that is nothing but plumbing', () => {
    expect(
      errorHeadline(
        'timestamp=2026-09-03T19:32:45.726Z level=error\nRead timed out\n  at x.py'
      )
    ).to.equal('Read timed out');
  });

  it('keeps a message that carries no prefix, and the raw line if every line is one', () => {
    expect(errorHeadline('Read timed out\n  at x.py')).to.equal(
      'Read timed out'
    );
    expect(errorHeadline('timestamp=2026-09-03T19:32:45.726Z')).to.equal(
      'timestamp=2026-09-03T19:32:45.726Z'
    );
    expect(errorHeadline('')).to.equal('');
    expect(errorHeadline(null)).to.equal('');
  });
});

describe('Needs you lanes', () => {
  function item(
    id: string,
    overrides: Record<string, unknown> = {},
    args: Record<string, unknown> = {}
  ): any {
    return {
      id,
      tool_name: 'ask_user',
      is_question: true,
      status: 'pending',
      requested_at: minutesAgo(10),
      item_kind: 'decide',
      urgency: 'today',
      effective_urgency: 'today',
      repo_key: 'github.com/example/app',
      tool_args: { question: `Question ${id}?`, ...args },
      ...overrides,
    };
  }

  function needsYou(inputs: AttentionInputs) {
    return deriveAttentionItems({ now: NOW, ...inputs }).needsYou;
  }

  function laneIds(section: ReturnType<typeof needsYou>, key: string) {
    const lane = section.open.find((entry) => entry.key === key);
    return lane ? lane.rows.map((row) => row.approval!.id) : [];
  }

  it('is empty, with no lanes, when nothing is open', () => {
    const section = needsYou({});
    expect(section.open).to.eql([]);
    expect(section.answered).to.equal(null);
    expect(section.count).to.equal(0);
  });

  it('assigns each kind to its lane and never draws an empty lane', () => {
    const section = needsYou({
      approvals: [
        {
          id: 'legacy-approval',
          tool_name: 'shell.run',
          status: 'pending',
          requested_at: minutesAgo(1),
        },
        item('urgent', { effective_urgency: 'now', urgency: 'now' }),
        item('decide-1'),
        item('act-1', { item_kind: 'act' }),
        item('provide-1', { item_kind: 'provide' }),
      ],
    });
    expect(section.open.map((lane) => lane.key)).to.eql([
      'waiting',
      'decisions',
      'todo',
    ]);
    expect(section.open.map((lane) => lane.title)).to.eql([
      'Waiting now',
      'Decisions',
      'To do',
    ]);
    expect(laneIds(section, 'waiting')).to.have.members([
      'legacy-approval',
      'urgent',
    ]);
    expect(laneIds(section, 'decisions')).to.eql(['decide-1']);
    expect(laneIds(section, 'todo')).to.eql(['act-1', 'provide-1']);
    expect(section.count).to.equal(5);

    const onlyDecisions = needsYou({ approvals: [item('decide-1')] });
    expect(onlyDecisions.open.map((lane) => lane.key)).to.eql(['decisions']);
  });

  it('declared "now" alone does not make an item waiting', () => {
    const section = needsYou({
      approvals: [
        item('declared', { urgency: 'now', effective_urgency: 'today' }),
      ],
    });
    expect(laneIds(section, 'decisions')).to.eql(['declared']);
  });

  it('leaves a row without item_kind exactly as before', () => {
    const legacy = {
      id: 'q-1',
      tool_name: 'ask_user',
      summary: 'Which region?',
      is_question: true,
      status: 'pending',
      requested_at: minutesAgo(5),
      managed_agent_name: 'Hermes',
    };
    const [row] = derive({ approvals: [legacy] });
    expect(row.title).to.equal('Question: Which region?');
    expect(row.severity).to.equal('critical');
    expect(row.approval!.humanItem).to.equal(undefined);
    expect(row.approval).to.not.have.property('humanItem');
  });

  it('draws every human item amber, even one somebody is waiting on', () => {
    const items = derive({
      approvals: [item('later'), item('urgent', { effective_urgency: 'now' })],
    });
    const byId = new Map(items.map((entry) => [entry.approval!.id, entry]));
    expect(byId.get('later')!.severity).to.equal('warning');
    expect(byId.get('urgent')!.severity).to.equal('warning');
    expect(byId.get('later')!.title).to.equal('Question later?');
  });

  it('reads blocks, source, default and the agent brief from tool_args', () => {
    const [row] = derive({
      approvals: [
        item(
          'd',
          { due_at: daysFromNow(1) },
          {
            options: ['Postgres', 'SQLite', 7],
            blocks: 'the schema migration',
            source: 'docs/plan.md',
            default_option: 'Postgres',
            continuation: { mode: 'resume', brief: 'Write the migration.' },
          }
        ),
      ],
    });
    const human = row.approval!.humanItem!;
    expect(human.kind).to.equal('decide');
    expect(human.options).to.eql(['Postgres', 'SQLite']);
    expect(human.blocks).to.equal('the schema migration');
    expect(human.source).to.equal('docs/plan.md');
    expect(human.defaultOption).to.equal('Postgres');
    expect(human.continuationMode).to.equal('resume');
    expect(human.brief).to.equal('Write the migration.');
    expect(human.repoKey).to.equal('github.com/example/app');
  });

  it('sorts decisions by due date, then by what they block', () => {
    const section = needsYou({
      approvals: [
        item('undated'),
        item('later', { due_at: daysFromNow(3) }),
        item('soon-unblocking', { due_at: daysFromNow(1) }),
        item(
          'soon-blocking',
          { due_at: daysFromNow(1) },
          { blocks: 'the release' }
        ),
      ],
    });
    expect(laneIds(section, 'decisions')).to.eql([
      'soon-blocking',
      'soon-unblocking',
      'later',
      'undated',
    ]);
  });

  it('draws five rows per lane and counts the rest', () => {
    const approvals = Array.from({ length: 8 }, (_, index) =>
      item(`d-${index}`, { due_at: daysFromNow(index + 1) })
    );
    const [lane] = needsYou({ approvals }).open;
    expect(lane.rows).to.have.length(5);
    expect(lane.total).to.equal(8);
    expect(lane.more).to.equal(3);
    expect(lane.rows.map((row) => row.approval!.id)).to.eql([
      'd-0',
      'd-1',
      'd-2',
      'd-3',
      'd-4',
    ]);
  });

  it('counts the same items the Overview strip counts', () => {
    const result = deriveAttentionItems({
      now: NOW,
      approvals: [
        item('a'),
        item('b', { item_kind: 'act' }),
        { id: 'c', status: 'pending', requested_at: minutesAgo(1) },
      ],
    });
    const approvalCount = result.items.filter(
      (entry) => entry.kind === 'approval'
    ).length;
    expect(result.needsYou.count).to.equal(approvalCount);
  });

  describe('answered, not picked up', () => {
    function answered(
      id: string,
      overrides: Record<string, unknown> = {},
      mode = 'resume'
    ): any {
      return item(
        id,
        {
          status: 'approved',
          resolved_at: minutesAgo(30),
          approver_comment: 'Postgres',
          answered_via: 'console',
          picked_up_at: null,
          ...overrides,
        },
        { continuation: { mode, brief: 'Write the migration.' } }
      );
    }

    it('lists answered items nobody collected, with answer and brief', () => {
      const section = needsYou({ answeredItems: [answered('x')] });
      expect(section.answered!.title).to.equal('Answered, not picked up');
      const [row] = section.answered!.rows;
      expect(row.answer).to.equal('Postgres');
      expect(row.brief).to.equal('Write the migration.');
      expect(row.stale).to.equal(false);
      // Nobody has anything left to do: not counted.
      expect(section.count).to.equal(0);
    });

    it('lists a waiting item once its caller is gone or a dialog showed it', () => {
      const section = needsYou({
        answeredItems: [
          answered(
            'stopped',
            { rule_context: { caller_stopped_at: minutesAgo(5) } },
            'waiting'
          ),
          answered('dialog', { dialog_shown: false }, 'waiting'),
          answered('still-there', {}, 'waiting'),
          answered('recorded', {}, 'record'),
          answered('defaulted', { defaulted_at: minutesAgo(5) }, 'record'),
        ],
      });
      expect(section.answered!.rows.map((row) => row.id)).to.have.members([
        'stopped',
        'dialog',
        'defaulted',
      ]);
    });

    it('lists a skipped item as an answer', () => {
      const section = needsYou({
        answeredItems: [
          answered('skip', { status: 'declined', approver_comment: null }),
        ],
      });
      expect(section.answered!.rows[0].answer).to.equal('Skipped');
    });

    it('names the person who overruled a default', () => {
      expect(
        answerProvenance(
          answered('o', {
            defaulted_at: minutesAgo(60),
            answered_via: 'console',
            answered_by: 'Jane Doe',
          })
        )
      ).to.equal('Jane Doe');
      expect(
        answerProvenance(
          answered('d', {
            defaulted_at: '2026-09-01T10:00:00Z',
            answered_via: 'default',
          })
        )
      ).to.equal('no answer, default applied 2026-09-01');
    });

    it('leaves out picked up, waiting, pending and legacy rows', () => {
      const section = needsYou({
        answeredItems: [
          answered('picked', { picked_up_at: minutesAgo(1) }),
          answered('waiter', {}, 'waiting'),
          answered('open', { status: 'pending' }),
          answered('legacy', { item_kind: null }),
          item('no-continuation', { status: 'approved' }),
        ],
      });
      expect(section.answered).to.equal(null);
    });

    it('names where the answer came from', () => {
      expect(
        answerProvenance(answered('t', { answered_via: 'terminal' }))
      ).to.equal('answered in terminal, unverified');
      expect(
        answerProvenance(
          answered('d', {
            answered_via: 'default',
            defaulted_at: '2026-09-01T09:00:00Z',
          })
        )
      ).to.equal('no answer, default applied 2026-09-01');
      expect(
        answerProvenance(answered('p', { answered_by: 'Jane Doe' }))
      ).to.equal('Jane Doe');
      expect(
        answerProvenance(answered('s', { answered_via: 'slack' }))
      ).to.equal('answered in slack');
    });

    it('marks stale deliveries and hides a dismissed one until it changes', () => {
      const stale = answered('s', { delivery_stale: true });
      const section = needsYou({ answeredItems: [stale] });
      expect(section.answered!.rows[0].stale).to.equal(true);

      const dismissal = {
        item_id: answeredItemId('s'),
        fingerprint: section.answered!.rows[0].fingerprint,
        reason: 'expected',
        snooze_until: null,
        created_at: NOW.toISOString(),
      } as any;
      expect(
        needsYou({ answeredItems: [stale], dismissals: [dismissal] }).answered
      ).to.equal(null);
      const reanswered = { ...stale, resolved_at: minutesAgo(1) };
      expect(
        needsYou({ answeredItems: [reanswered], dismissals: [dismissal] })
          .answered
      ).to.not.equal(null);
    });
  });
});
