import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './activity-feed.ts';
import {
  feedCategory,
  AUDIT_PAGE_SIZE,
  FEED_CAP,
  FEED_INITIAL_ROWS,
  feedEventFromAuditGroup,
  feedEventFromRealtime,
  outcomeLabel,
} from './activity-feed';
import type { ActivityFeed, AuditGroupLike } from './activity-feed';

const NOW = new Date().toISOString();

function auditGroup(
  action: string,
  overrides: Partial<AuditGroupLike['primary_event']> = {},
  outcome = 'executed'
): AuditGroupLike {
  return {
    correlation_id: null,
    outcome,
    primary_event: {
      id: `audit-${action}-${overrides.id || '1'}`,
      user_id: 'user-1',
      action,
      resource_id: null,
      status: outcome,
      details: {},
      timestamp: NOW,
      ...overrides,
    },
  };
}

/**
 * Answer the feed's startup requests with a fixed timeline.
 *
 * `pages` is the audit timeline in fetch order: one array per page the feed
 * asks for. `users` decides how `/api/v1/users` behaves, since the actor
 * lookup is the other startup request and its failure must not cost rows.
 */
function stubFetch(
  pages: AuditGroupLike[][],
  users: 'ok' | 'reject' | 'forbidden' | 'odd-shape' = 'ok'
): { restore: () => void; urls: string[] } {
  const original = window.fetch;
  const urls: string[] = [];
  let page = 0;
  window.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input.toString();
    urls.push(url);
    if (url.includes('/audit-logs/grouped')) {
      const groups = pages[Math.min(page, pages.length - 1)] || [];
      page += 1;
      return new Response(
        JSON.stringify({
          groups,
          total: groups.length,
          skip: 0,
          limit: 50,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      );
    }
    if (users === 'reject') throw new Error('network down');
    if (users === 'forbidden') {
      return new Response(JSON.stringify({ detail: 'nope' }), { status: 403 });
    }
    const body =
      users === 'odd-shape'
        ? { items: [{ id: 'user-1', username: 'dimo' }] }
        : { users: [{ id: 'user-1', username: 'dimo', full_name: 'Dimo' }] };
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  }) as typeof window.fetch;
  return {
    restore: () => {
      window.fetch = original;
    },
    urls,
  };
}

/** A successful gateway call: traffic the feed drops, whole pages of it. */
function gatewayNoise(count: number): AuditGroupLike[] {
  return Array.from({ length: count }, (_, index) =>
    auditGroup(
      'model_gateway_request',
      {
        id: `noise-${index}`,
        resource_id: 'deepseek/deepseek-v4-pro',
        status: 'success',
        details: { model_alias: 'deepseek/deepseek-v4-pro', status_code: 200 },
      },
      'success'
    )
  );
}

async function feed(autoload = false): Promise<ActivityFeed> {
  const el = await fixture<ActivityFeed>(html`
    <activity-feed
      .autoload=${autoload}
      .flows=${[{ id: 'flow-1', name: 'Merge Request Reviewer' }]}
      .executions=${[
        {
          id: 'exec-1',
          flow_id: 'flow-1',
          flow_name: 'Merge Request Reviewer',
          status: 'FAILED',
          start_time: NOW,
          trigger_subject: 'spacecode/preloop-ios !17',
          trigger_subject_url:
            'https://gitlab.com/spacecode/preloop-ios/-/merge_requests/17',
        },
      ]}
      .budgetPolicies=${[{ period: 'daily', soft_limit_usd: 80, hard_limit_usd: 100 }]}
    ></activity-feed>
  `);
  await el.updateComplete;
  return el;
}

function rowText(el: ActivityFeed): string[] {
  return Array.from(el.shadowRoot!.querySelectorAll('.row')).map((row) =>
    (row.textContent || '').replace(/\s+/g, ' ').trim()
  );
}

/**
 * The list in order, rows and the divider alike, so a test can say what sits
 * above the "Earlier" line and what sits below it.
 */
function listItems(el: ActivityFeed): string[] {
  const list = el.shadowRoot!.querySelector('.rows');
  return Array.from(list?.children || []).map((node) =>
    node.classList.contains('earlier')
      ? 'earlier'
      : (node.textContent || '').replace(/\s+/g, ' ').trim()
  );
}

describe('activity-feed', () => {
  describe('reading events', () => {
    it('names a failed run and links its subject out', () => {
      const event = feedEventFromRealtime(
        'flow_executions',
        {
          execution_id: 'exec-1',
          flow_id: 'flow-1',
          type: 'status_update',
          timestamp: NOW,
          payload: { status: 'FAILED' },
        },
        {
          flows: [{ id: 'flow-1', name: 'Merge Request Reviewer' }],
          executions: [
            {
              id: 'exec-1',
              trigger_subject: 'spacecode/preloop-ios !17',
              trigger_subject_url: 'https://example.test/mr/17',
            },
          ],
        }
      );
      expect(event?.text).to.equal('Merge Request Reviewer failed');
      expect(event?.tone).to.equal('danger');
      expect(event?.href).to.equal('/console/flows/executions/exec-1');
      expect(event?.subject?.trigger_subject).to.equal(
        'spacecode/preloop-ios !17'
      );
    });

    it('carries the failure category of a failed run', () => {
      const event = feedEventFromRealtime('flow_executions', {
        execution_id: 'exec-3',
        type: 'status_update',
        timestamp: NOW,
        payload: {
          status: 'FAILED',
          flow_name: 'Pull Request Reviewer',
          failure_category: 'model_transient',
        },
      });
      expect(event?.failureCategory).to.equal('model_transient');
      const labels = (event?.fields || []).map((field) => field.label);
      // Beside the status it qualifies, above the error text it summarises.
      expect(labels.indexOf('Failure')).to.equal(labels.indexOf('Status') + 1);
      expect(
        (event?.fields || []).find((field) => field.label === 'Failure')?.value
      ).to.equal('model transient');
    });

    it('falls back to the executions the page holds, and to nothing', () => {
      const fromContext = feedEventFromRealtime(
        'flow_executions',
        {
          execution_id: 'exec-1',
          type: 'status_update',
          timestamp: NOW,
          payload: { status: 'FAILED', flow_name: 'PR Reviewer' },
        },
        {
          executions: [{ id: 'exec-1', failure_category: 'runner_conflict' }],
        }
      );
      expect(fromContext?.failureCategory).to.equal('runner_conflict');

      const older = feedEventFromRealtime('flow_executions', {
        execution_id: 'exec-2',
        type: 'status_update',
        timestamp: NOW,
        payload: { status: 'FAILED', flow_name: 'PR Reviewer' },
      });
      expect(older?.failureCategory).to.equal(null);
      expect((older?.fields || []).map((field) => field.label)).to.not.contain(
        'Failure'
      );
    });

    it('carries the duration of a run that succeeded', () => {
      const end = new Date(Date.now() - 1000);
      const start = new Date(end.getTime() - 187000);
      const event = feedEventFromRealtime('flow_executions', {
        execution_id: 'exec-2',
        type: 'status_update',
        timestamp: end.toISOString(),
        payload: {
          status: 'SUCCEEDED',
          flow_name: 'Pull Request Reviewer',
          start_time: start.toISOString(),
          end_time: end.toISOString(),
        },
      });
      expect(event?.text).to.equal('Pull Request Reviewer succeeded');
      expect(event?.tone).to.equal('success');
      expect(event?.trail).to.equal('3m 7s');
    });

    it('attributes an approval to its agent, key, session and run', () => {
      const requested = feedEventFromRealtime('approvals', {
        type: 'approval_created',
        approval_request_id: 'req-9',
        tool_name: 'Bash',
        managed_agent_id: 'agent-1',
        managed_agent_name: 'Claude Code (laptop)',
        api_key_id: 'key-1',
        runtime_session_id: 'session-1',
        execution_id: 'exec-1',
        timestamp: NOW,
      });

      expect(requested?.attribution).to.deep.include({
        managed_agent_id: 'agent-1',
        managed_agent_name: 'Claude Code (laptop)',
        api_key_id: 'key-1',
        runtime_session_id: 'session-1',
        execution_id: 'exec-1',
      });
      // The agent is on the attribution line now, not a second plain field.
      expect(
        (requested?.fields || []).map((item) => item.label)
      ).to.not.include('Agent');
    });

    it('attributes a key-only approval, and none at all when nothing is known', () => {
      const keyOnly = feedEventFromRealtime('approvals', {
        type: 'approval_created',
        approval_request_id: 'req-10',
        tool_name: 'Bash',
        api_key_id: 'key-2',
        timestamp: NOW,
      });
      expect(keyOnly?.attribution?.api_key_id).to.equal('key-2');
      expect(keyOnly?.attribution?.managed_agent_id).to.equal(null);

      const anonymous = feedEventFromRealtime('approvals', {
        type: 'approval_created',
        approval_request_id: 'req-11',
        tool_name: 'Bash',
        timestamp: NOW,
      });
      expect(anonymous?.attribution).to.equal(undefined);
    });

    it('reads sessions, approvals, budgets, gateway failures and agents', () => {
      const session = feedEventFromRealtime('runtime_sessions', {
        type: 'runtime_session_created',
        timestamp: NOW,
        payload: {
          runtime_session_id: 'sess-1',
          runtime_principal_name: 'Hermes',
        },
      });
      expect(session?.text).to.equal('Hermes started a session');
      expect(session?.tone).to.equal('neutral');
      expect(session?.href).to.equal(
        '/console/runtime-sessions?sessionId=sess-1'
      );

      const requested = feedEventFromRealtime('approvals', {
        type: 'approval_created',
        approval_request_id: 'req-1',
        tool_name: 'Bash',
        managed_agent_name: 'Claude Code',
        timestamp: NOW,
      });
      expect(requested?.text).to.equal(
        'Approval requested: Bash (Claude Code)'
      );
      expect(requested?.tone).to.equal('warning');
      expect(requested?.href).to.equal('/console/approval/req-1');

      const approved = feedEventFromRealtime(
        'approvals',
        {
          type: 'approval_approved',
          approval_request_id: 'req-1',
          tool_name: 'Bash',
          approver_id: 'user-1',
          timestamp: NOW,
        },
        { users: [{ id: 'user-1', username: 'dimo' }] }
      );
      expect(approved?.text).to.equal('Approval approved by dimo: Bash');
      expect(approved?.tone).to.equal('success');

      const budget = feedEventFromRealtime(
        'budget_health',
        {
          type: 'budget_health_updated',
          timestamp: NOW,
          payload: {
            budget: { soft_limit_exceeded: true, account_soft_limit_usd: 80 },
          },
        },
        { budgetPolicies: [{ period: 'daily', soft_limit_usd: 80 }] }
      );
      expect(budget?.text).to.equal('Daily budget soft limit reached · $80.00');
      expect(budget?.tone).to.equal('warning');
      expect(budget?.budget).to.equal(true);

      const gateway = feedEventFromRealtime('gateway_activity', {
        type: 'model_gateway_call',
        timestamp: NOW,
        payload: {
          api_usage_id: 'usage-1',
          status_code: 502,
          requested_model: 'deepseek/deepseek-v4-pro',
        },
      });
      expect(gateway?.text).to.equal(
        'Gateway request failed · deepseek/deepseek-v4-pro · 502'
      );
      expect(gateway?.tone).to.equal('danger');
      expect(gateway?.href).to.equal('/console/cost/gateway');

      const agent = feedEventFromRealtime('managed_agents', {
        type: 'managed_agent_created',
        timestamp: NOW,
        payload: { agent_id: 'agent-1', display_name: 'Hermes' },
      });
      expect(agent?.text).to.equal('Hermes connected');
      expect(agent?.href).to.equal('/console/agents/agent-1');
    });

    it('drops traffic that is not news', () => {
      expect(
        feedEventFromRealtime('gateway_activity', {
          type: 'model_gateway_call',
          payload: { status_code: 200, model_alias: 'gpt-5' },
        })
      ).to.equal(null);
      expect(
        feedEventFromRealtime('runtime_sessions', {
          type: 'runtime_session_updated',
          payload: { runtime_session_id: 'sess-1' },
        })
      ).to.equal(null);
      expect(
        feedEventFromRealtime('managed_agents', {
          type: 'managed_agent_updated',
          payload: { agent_id: 'agent-1' },
        })
      ).to.equal(null);
    });

    it('keeps the OAuth client beside the current member name', () => {
      const event = feedEventFromAuditGroup(
        auditGroup('tool_call', {
          details: {
            runtime_principal_type: 'mcp_oauth',
            runtime_principal_name: 'Notebook, signed in as old',
          },
        }),
        { users: [{ id: 'user-1', username: 'old', full_name: 'Jane Doe' }] }
      );
      expect(event?.actor).to.equal('Notebook, signed in as Jane Doe');
    });

    it('leads a tool line with the caller and links to that session', () => {
      const event = feedEventFromAuditGroup(
        auditGroup(
          'tool_call',
          {
            id: 't1',
            resource_id: 'get_pull_request',
            details: {
              runtime_principal_name: 'Pull Request Reviewer',
              runtime_session_id: 'sess-7',
              mcp_server_name: 'gitlab',
            },
          },
          'allow'
        )
      );
      expect(event?.text).to.equal(
        'Pull Request Reviewer ran get_pull_request'
      );
      expect(event?.tone).to.equal('neutral');
      expect(event?.href).to.equal(
        '/console/runtime-sessions?sessionId=sess-7'
      );
      expect(event?.kind).to.equal('tool');
      const labels = (event?.fields || []).map((item) => item.label);
      expect(labels).to.include('Tool');
      expect(labels).to.include('Server');
    });

    it('words a rule change in sentence case (U-13)', () => {
      const event = feedEventFromAuditGroup(
        auditGroup(
          'configuration_change',
          {
            id: 'r1',
            resource_id: 'tool_rule',
            details: { config_type: 'tool_rule', action: 'created' },
          },
          'success'
        )
      );
      expect(event?.text).to.equal('Tool rule created');
    });

    it('names the policy file and describes a rollback', () => {
      const event = feedEventFromAuditGroup(
        auditGroup(
          'configuration_change',
          {
            id: 'p1',
            resource_id: 'policy',
            details: {
              config_type: 'policy',
              action: 'rolled_back',
              new_value: { name: 'v3', version_number: 3 },
            },
          },
          'success'
        )
      );
      expect(event?.text).to.equal('Policy file rolled back · v3');
      expect(event?.entity).to.equal('v3');
    });

    it('says what happened to a tool call, caller first', () => {
      const shape = (outcome: string, status = outcome) =>
        feedEventFromAuditGroup(
          auditGroup(
            'tool_call',
            {
              id: `t-${outcome}`,
              status,
              resource_id: 'Bash',
              details: { managed_agent_name: 'Claude Code' },
            },
            outcome
          )
        );
      expect(shape('failed')?.text).to.equal('Claude Code failed to run Bash');
      for (const status of ['denied', 'refused', 'declined']) {
        expect(shape(status)?.text).to.equal(
          'Claude Code was blocked from Bash'
        );
      }
      expect(shape('approved', 'pending_approval')?.text).to.equal(
        'Claude Code received approval for Bash'
      );
      expect(shape('expired')?.text).to.equal(
        'Claude Code’s call to Bash expired'
      );
      expect(shape('deny')?.text).to.equal('Claude Code was blocked from Bash');
      expect(shape('require_approval')?.text).to.equal(
        'Claude Code needs approval for Bash'
      );
    });

    it('leaves standalone policy allow and require-approval decisions out (B-05)', () => {
      // An allow is a tool call going through, and a require-approval
      // decision already has its own "Approval requested" row: traffic, not
      // news.
      for (const action of ['policy_allow', 'policy_require_approval']) {
        expect(
          feedEventFromAuditGroup(
            auditGroup(action, { id: action, resource_id: 'Bash' }, 'success'),
            { users: [{ id: 'user-1', username: 'dimo' }] }
          )
        ).to.equal(null);
      }
    });

    it('leaves account switches out and words a dotted sign-in (B-05)', () => {
      const users = { users: [{ id: 'user-1', username: 'dimo' }] };
      expect(
        feedEventFromAuditGroup(
          auditGroup('user.switch_account.in', { id: 's1' }, 'success'),
          users
        )
      ).to.equal(null);
      expect(
        feedEventFromAuditGroup(
          auditGroup('user.switch_account.out', { id: 's2' }, 'success'),
          users
        )
      ).to.equal(null);
      const login = feedEventFromAuditGroup(
        auditGroup('user.login', { id: 'l1' }, 'success'),
        users
      );
      expect(login?.text).to.equal('dimo signed in');
    });

    it('humanises a dotted event type it has no recipe for (B-05)', () => {
      const event = feedEventFromAuditGroup(
        auditGroup('team.member_added', { id: 'm1' }, 'success'),
        { users: [{ id: 'user-1', username: 'dimo' }] }
      );
      expect(event?.text).to.equal('Team member added by dimo');
      const odd = feedEventFromAuditGroup(
        auditGroup('widget.frobnicate', { id: 'w2' }, 'success'),
        { users: [{ id: 'user-1', username: 'dimo' }] }
      );
      expect(odd?.text).to.equal('Widget frobnicate · dimo');
    });

    it('never drops an audit event type it has no recipe for', () => {
      const event = feedEventFromAuditGroup(
        auditGroup('api_key_created', { id: 'k1' }, 'success'),
        { users: [{ id: 'user-1', username: 'dimo' }] }
      );
      expect(event?.text).to.equal('API key created by dimo');
      expect(event?.href).to.equal('/console/audit?event_type=api_key_created');

      const odd = feedEventFromAuditGroup(
        auditGroup('widget_frobnicated', { id: 'w1' }, 'success'),
        { users: [{ id: 'user-1', username: 'dimo' }] }
      );
      expect(odd?.text).to.equal('Widget frobnicated · dimo');
    });
  });

  describe('the card', () => {
    it('chips the failure category onto a failed run row', async () => {
      const el = await feed();
      el.ingest('flow_executions', {
        execution_id: 'exec-1',
        flow_id: 'flow-1',
        type: 'status_update',
        timestamp: NOW,
        payload: { status: 'FAILED', failure_category: 'no_confirmation' },
      });
      await el.updateComplete;

      const chip = el.shadowRoot!.querySelector('.row sl-badge')!;
      expect(chip.textContent!.trim()).to.equal('No confirmation');
      expect(chip.getAttribute('variant')).to.equal('neutral');
      expect(rowText(el)[0]).to.contain('Merge Request Reviewer failed');
    });

    it('leaves the row alone when no category came with it', async () => {
      const el = await feed();
      el.ingest('flow_executions', {
        execution_id: 'exec-1',
        flow_id: 'flow-1',
        type: 'status_update',
        timestamp: NOW,
        payload: { status: 'FAILED' },
      });
      await el.updateComplete;

      expect(el.shadowRoot!.querySelector('.row sl-badge')).to.not.exist;
    });

    it('fills from the audit timeline, newest first', async () => {
      localStorage.setItem('accessToken', 'test-token');
      const { restore } = stubFetch([
        [
          auditGroup('runtime_session_created', {
            id: 'a',
            resource_id: 'sess-9',
            details: { runtime_principal_name: 'Hermes' },
            timestamp: new Date(Date.now() - 600000).toISOString(),
          }),
          auditGroup(
            'tool_call',
            { id: 'b', resource_id: 'Bash', timestamp: NOW },
            'failed'
          ),
        ],
      ]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(() => rowText(el).length === 2, 'timeline rows appear');
      expect(rowText(el)[0]).to.contain('failed to run Bash');
      expect(rowText(el)[1]).to.contain('Hermes started a session');
      restore();
      localStorage.removeItem('accessToken');
    });

    it('asks for the news by name past a wall of gateway traffic', async () => {
      // The staging 03:00 bug: the newest audit page was 50 successful
      // gateway calls, which are not news, so the feed read "Nothing yet"
      // while the audit page listed events from a minute before. Paging past
      // the wall only works when the wall is thin, so the second question
      // names the actions instead of stepping over the traffic.
      localStorage.setItem('accessToken', 'test-token');
      const { restore, urls } = stubFetch([
        gatewayNoise(AUDIT_PAGE_SIZE),
        [
          auditGroup(
            'tool_call',
            {
              id: 'deep',
              resource_id: 'get_pull_request',
              details: { runtime_principal_name: 'Pull Request Reviewer' },
              timestamp: NOW,
            },
            'allow'
          ),
        ],
      ]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(() => rowText(el).length === 1, 'the news is found');
      expect(rowText(el)[0]).to.contain('get_pull_request');
      const audit = urls.filter((url) => url.includes('/audit-logs/grouped'));
      expect(audit.length).to.be.greaterThan(1);
      expect(audit[1]).to.not.contain('start_date=');
      expect(audit[1]).to.contain('event_type=tool_call');
      restore();
      localStorage.removeItem('accessToken');
    });

    it('starts the Overview news slice before the day read settles', async () => {
      localStorage.setItem('accessToken', 'test-token');
      const original = window.fetch;
      const urls: string[] = [];
      let finishDay!: (value: Response) => void;
      const day = new Promise<Response>((resolve) => {
        finishDay = resolve;
      });
      window.fetch = async (input) => {
        const url = String(input);
        urls.push(url);
        if (url.includes('start_date=')) return day;
        return new Response(
          JSON.stringify(url.includes('/users') ? [] : { groups: [] })
        );
      };
      try {
        const el = await fixture<ActivityFeed>(
          html`<activity-feed .parallelHistory=${true}></activity-feed>`
        );
        await waitUntil(
          () =>
            urls.filter((url) => url.includes('/audit-logs/grouped')).length ===
            2
        );
        expect(
          urls.some((url) => url.includes('event_type=tool_call'))
        ).to.equal(true);
        finishDay(new Response(JSON.stringify({ groups: [] })));
        await waitUntil(() => !el.shadowRoot!.querySelector('.skeleton-row'));
        expect(
          urls.filter((url) => url.includes('/audit-logs/grouped'))
        ).to.have.length(2);
      } finally {
        finishDay(new Response(JSON.stringify({ groups: [] })));
        window.fetch = original;
        localStorage.removeItem('accessToken');
      }
    });

    it('fills a tool-only feed past a page of session and sign-in events', async () => {
      // Fleet activity lists tool calls. Twenty session and sign-in groups
      // used to fill the rail before a tool call was read, and the card then
      // showed "Nothing yet" under a histogram full of calls.
      localStorage.setItem('accessToken', 'test-token');
      const original = window.fetch;
      const urls: string[] = [];
      const at = (n: number) => new Date(Date.now() - n * 60_000).toISOString();
      const noise = Array.from({ length: 20 }, (_, n) => ({
        correlation_id: null,
        outcome: 'success',
        primary_event: {
          id: `noise-${n}`,
          action: n % 2 ? 'authentication' : 'runtime_session_created',
          status: 'success',
          timestamp: at(n + 1),
          details: {},
        },
        sub_events: [],
      }));
      const tool = {
        correlation_id: 'c-1',
        outcome: 'executed',
        primary_event: {
          id: 'tool-1',
          action: 'tool_call',
          resource_id: 'create_issue',
          status: 'executed',
          timestamp: at(30),
          details: { runtime_principal_name: 'Example agent' },
        },
        sub_events: [],
      };
      window.fetch = (async (input: RequestInfo | URL) => {
        const url = String(input);
        urls.push(url);
        if (url.includes('/audit-logs/grouped')) {
          // The server honours the filter: tool calls only when asked.
          const groups = url.includes('event_type=tool_call')
            ? [tool]
            : [...noise, tool];
          return new Response(JSON.stringify({ groups, total: groups.length }));
        }
        return new Response(JSON.stringify([]));
      }) as typeof window.fetch;
      try {
        const el = await fixture<ActivityFeed>(
          html`<activity-feed
            .preview=${6}
            .parallelHistory=${true}
            ?onlyTools=${true}
          ></activity-feed>`
        );
        await waitUntil(() => el.previewRows.length > 0, 'no tool row listed');
        expect(el.previewRows[0].event.id).to.equal('tool-1');
        const audit = urls.filter((url) => url.includes('/audit-logs/grouped'));
        // The last day is part of the newest page, so one read is enough.
        expect(audit).to.have.length(1);
        for (const url of audit) {
          expect(
            new URL(url, 'http://x').searchParams.getAll('event_type')
          ).to.deep.equal(['tool_call']);
        }
        // A socket event that is not a tool call is not kept either.
        el.ingest('audit', {
          id: 'signin-live',
          action: 'authentication',
          status: 'success',
          timestamp: new Date().toISOString(),
        });
        expect(
          el['events'].some((e: { id: string }) => e.id === 'signin-live')
        ).to.equal(false);
      } finally {
        window.fetch = original;
        localStorage.removeItem('accessToken');
      }
    });

    it('never reads the same drowned page twice', async () => {
      // The prod bug of 2026-09-08. A gateway doing thousands of calls a day
      // fills every unfiltered page with traffic the feed drops, and dropping
      // the date bound asks for the very same newest groups again: six
      // requests, three hundred groups, no rows. The newest page is read once
      // and the rest of the fill names what it wants.
      localStorage.setItem('accessToken', 'test-token');
      const { restore, urls } = stubFetch([gatewayNoise(AUDIT_PAGE_SIZE)]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(
        () => !el.shadowRoot!.querySelector('.skeleton-row'),
        'the fill finishes'
      );
      const audit = urls.filter((url) => url.includes('/audit-logs/grouped'));
      expect(audit.length).to.equal(4);
      expect(audit[0]).to.contain('start_date=');
      expect(audit[0]).to.not.contain('event_type=');
      // The news slice: named actions, no date bound, and its own three
      // pages, the last two asked for together.
      for (const url of audit.slice(1)) {
        expect(url).to.not.contain('start_date=');
        expect(url).to.contain('event_type=tool_call');
        expect(url).to.not.contain('event_type=model_gateway_request');
      }
      expect(audit[2]).to.contain(`skip=${AUDIT_PAGE_SIZE}`);
      expect(audit[3]).to.contain(`skip=${AUDIT_PAGE_SIZE * 2}`);
      // The feed never shows a total, so it never asks for an exact one: an
      // uncapped count of a long trail failed the request on prod (#1693).
      for (const url of audit) expect(url).to.contain('count_limit=1');
      restore();
      localStorage.removeItem('accessToken');
    });

    it('fills the rail when every unfiltered page is gateway traffic', async () => {
      // An account doing thousands of gateway calls a day: the newest audit
      // groups are successful `model_gateway_request`, which is not news.
      // No unfiltered page, windowed or not, ever holds a row, so this is the
      // case the paging fallback could not reach and the rail read
      // "Nothing yet" under a full history.
      localStorage.setItem('accessToken', 'test-token');
      const original = window.fetch;
      const urls: string[] = [];
      const history = Array.from({ length: FEED_INITIAL_ROWS }, (_, index) =>
        auditGroup(
          'runtime_session_created',
          {
            id: `hist-${index}`,
            resource_id: `sess-${index}`,
            details: { runtime_principal_name: 'Hermes' },
            timestamp: new Date(
              Date.now() - (index + 1) * 3600000
            ).toISOString(),
          },
          'created'
        )
      );
      window.fetch = (async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        urls.push(url);
        if (url.includes('/audit-logs/grouped')) {
          // The server answers what it is asked: an unfiltered read is the
          // newest groups, which are all traffic, however deep it pages.
          const news = url.includes('event_type=');
          const groups = news ? history : gatewayNoise(AUDIT_PAGE_SIZE);
          return new Response(
            JSON.stringify({ groups, total: 14000, skip: 0, limit: 50 }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response(JSON.stringify({ users: [] }), { status: 200 });
      }) as typeof window.fetch;

      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(
        () => rowText(el).length === FEED_INITIAL_ROWS,
        'the history fills the rail under the traffic'
      );
      expect(rowText(el)[0]).to.contain('Hermes started a session');
      expect(listItems(el)[0]).to.equal('earlier');
      window.fetch = original;
      localStorage.removeItem('accessToken');
    });

    it('paints during a slow host lookup and respects an empty answer', async () => {
      localStorage.setItem('accessToken', 'test-token');
      const { restore, urls } = stubFetch([
        [auditGroup('api_key_created', { id: 'slow' }, 'success')],
      ]);
      try {
        const el = document.createElement('activity-feed') as ActivityFeed;
        el.usersFromHost = true;
        document.body.append(el);
        try {
          await waitUntil(
            () => rowText(el).length === 1,
            'the audit row paints while the host lookup is pending',
            { timeout: 5000 }
          );
          expect(urls.filter((url) => url.includes('/api/v1/users'))).to.be
            .empty;
          el.users = [];
          await el.updateComplete;
          expect(rowText(el)).to.have.length(1);
          expect(urls.filter((url) => url.includes('/api/v1/users'))).to.be
            .empty;
        } finally {
          el.remove();
        }
      } finally {
        restore();
        localStorage.removeItem('accessToken');
      }
    });

    it('uses the people list the host already fetched', async () => {
      localStorage.setItem('accessToken', 'test-token');
      const { restore, urls } = stubFetch([
        [auditGroup('api_key_created', { id: 'k3' }, 'success')],
      ]);
      const el = await fixture<ActivityFeed>(html`
        <activity-feed
          usersFromHost
          .users=${[{ id: 'user-1', username: 'dimo' }]}
        ></activity-feed>
      `);
      await waitUntil(() => rowText(el).length === 1, 'the row is there');

      expect(rowText(el)[0]).to.contain('API key created by dimo');
      expect(
        urls.some((url) => url.includes('/api/v1/users')),
        'no second users request'
      ).to.be.false;
      restore();
      localStorage.removeItem('accessToken');
    });

    it('keeps paging when a page folds down to one row', async () => {
      // Staging at 03:00: twelve events, all of them the same agent calling
      // the same two tools, so the fill hit its twelve and the rail showed
      // three lines in a 240px box. Rows are what has to be counted.
      localStorage.setItem('accessToken', 'test-token');
      const sameCall = (index: number) =>
        auditGroup(
          'tool_call',
          {
            id: `same-${index}`,
            resource_id: 'update_pull_request',
            details: { runtime_principal_name: 'Pull Request Reviewer' },
            timestamp: new Date(Date.now() - index * 1000).toISOString(),
          },
          'allow'
        );
      const { restore, urls } = stubFetch([
        Array.from({ length: 20 }, (_, index) => sameCall(index)).concat(
          gatewayNoise(AUDIT_PAGE_SIZE - 20)
        ),
        [
          auditGroup('runtime_session_created', {
            id: 'older',
            resource_id: 'sess-9',
            details: { runtime_principal_name: 'Hermes' },
            timestamp: new Date(Date.now() - 90000).toISOString(),
          }),
        ],
      ]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(() => rowText(el).length === 2, 'the older row arrives');
      expect(rowText(el)[0]).to.contain('×20');
      expect(rowText(el)[1]).to.contain('Hermes started a session');
      expect(
        urls.filter((url) => url.includes('/audit-logs/grouped')).length
      ).to.be.greaterThan(1);
      restore();
      localStorage.removeItem('accessToken');
    });

    it('renders rows even when the user lookup fails', async () => {
      localStorage.setItem('accessToken', 'test-token');
      const { restore } = stubFetch(
        [
          [
            auditGroup(
              'tool_call',
              { id: 'x', resource_id: 'Bash', timestamp: NOW },
              'failed'
            ),
            auditGroup('api_key_created', { id: 'k' }, 'success'),
          ],
        ],
        'reject'
      );
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(() => rowText(el).length === 2, 'rows survive');
      expect(rowText(el).join(' ')).to.contain('failed to run Bash');
      restore();
      localStorage.removeItem('accessToken');
    });

    it('survives a user list in a shape it did not expect', async () => {
      // `{ items: [...] }` used to be stored as-is, and the first `.find`
      // on it threw through the whole fill.
      localStorage.setItem('accessToken', 'test-token');
      const { restore } = stubFetch(
        [[auditGroup('api_key_created', { id: 'k2' }, 'success')]],
        'odd-shape'
      );
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(() => rowText(el).length === 1, 'the row is there');
      expect(rowText(el)[0]).to.contain('API key created');
      restore();
      localStorage.removeItem('accessToken');
    });

    it('falls back to the newest events when the last day is empty', async () => {
      localStorage.setItem('accessToken', 'test-token');
      const old = new Date(Date.now() - 40 * 3600 * 1000).toISOString();
      const { restore, urls } = stubFetch([
        [],
        [
          auditGroup(
            'runtime_session_created',
            {
              id: 'old',
              resource_id: 'sess-old',
              details: { runtime_principal_name: 'Hermes' },
              timestamp: old,
            },
            'created'
          ),
        ],
      ]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(() => rowText(el).length === 1, 'yesterday still shows');
      expect(rowText(el)[0]).to.contain('Hermes started a session');
      const audit = urls.filter((url) => url.includes('/audit-logs/grouped'));
      expect(audit[0]).to.contain('start_date=');
      expect(audit[1]).to.not.contain('start_date=');
      restore();
      localStorage.removeItem('accessToken');
    });

    it('reads history when the last day is full of dropped traffic', async () => {
      // The newest page is successful gateway calls, which the feed drops, so
      // the day produced no rows. Without a second question the card said
      // "Nothing yet" while /console/audit listed real history. The news
      // slice pages here because its own first pages fold to nothing too.
      localStorage.setItem('accessToken', 'test-token');
      const old = new Date(Date.now() - 40 * 3600 * 1000).toISOString();
      const { restore, urls } = stubFetch([
        gatewayNoise(AUDIT_PAGE_SIZE),
        gatewayNoise(AUDIT_PAGE_SIZE),
        gatewayNoise(AUDIT_PAGE_SIZE),
        [
          auditGroup(
            'runtime_session_created',
            {
              id: 'old',
              resource_id: 'sess-old',
              details: { runtime_principal_name: 'Hermes' },
              timestamp: old,
            },
            'created'
          ),
        ],
      ]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(
        () => rowText(el).length === 1,
        'history under the noise'
      );
      expect(rowText(el)[0]).to.contain('Hermes started a session');
      expect(listItems(el)[0]).to.equal('earlier');
      const audit = urls.filter((url) => url.includes('/audit-logs/grouped'));
      expect(audit.length).to.equal(4);
      expect(audit[0]).to.contain('start_date=');
      // The day is read once. Everything after it is the news slice, which
      // asks by action and pages until it has rows.
      expect(audit[1]).to.contain('event_type=');
      expect(audit[2]).to.contain(`skip=${AUDIT_PAGE_SIZE}`);
      expect(audit[3]).to.contain(`skip=${AUDIT_PAGE_SIZE * 2}`);
      restore();
      localStorage.removeItem('accessToken');
    });

    it('fills the rail from history on a quiet account, under an Earlier line', async () => {
      // A quiet account: nothing in the last day, a full history behind it,
      // and a card that said "Nothing yet" until the next socket message
      // arrived.
      localStorage.setItem('accessToken', 'test-token');
      const history = Array.from({ length: FEED_INITIAL_ROWS }, (_, index) =>
        auditGroup(
          'api_key_created',
          {
            id: `h${index}`,
            timestamp: new Date(
              Date.now() - (2 * 86400000 + index * 60000)
            ).toISOString(),
          },
          'success'
        )
      );
      const { restore, urls } = stubFetch([[], history]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(
        () => rowText(el).length === FEED_INITIAL_ROWS,
        'the history fills the rail'
      );
      expect(rowText(el)[0]).to.contain('API key created');
      // Age is stated in the row, so nobody reads two-day-old history as news.
      expect(
        el.shadowRoot!.querySelector('.when')!.textContent!.trim()
      ).to.equal('2d ago');
      // Everything here is history, so the divider heads the list.
      const items = listItems(el);
      expect(items[0]).to.equal('earlier');
      expect(items.length).to.equal(FEED_INITIAL_ROWS + 1);
      expect(
        el.shadowRoot!.querySelector('.earlier')!.textContent!.trim()
      ).to.equal('Earlier');
      const audit = urls.filter((url) => url.includes('/audit-logs/grouped'));
      expect(audit.length).to.equal(2);
      expect(audit[0]).to.contain('start_date=');
      expect(audit[1]).to.not.contain('start_date=');
      restore();
      localStorage.removeItem('accessToken');
    });

    it('prepends a live row above the divider and not a second time', async () => {
      localStorage.setItem('accessToken', 'test-token');
      const historyGroup = auditGroup(
        'api_key_created',
        {
          id: 'shared',
          timestamp: new Date(Date.now() - 3 * 86400000).toISOString(),
        },
        'success'
      );
      const { restore } = stubFetch([[], [historyGroup]]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(() => rowText(el).length === 1, 'the history row lands');

      el.ingest('flow_executions', {
        execution_id: 'exec-live',
        flow_id: 'flow-1',
        type: 'status_update',
        timestamp: NOW,
        payload: { status: 'FAILED', flow_name: 'Merge Request Reviewer' },
      });
      await el.updateComplete;
      const items = listItems(el);
      expect(items[0]).to.contain('Merge Request Reviewer failed');
      expect(items[1]).to.equal('earlier');
      expect(items[2]).to.contain('API key created');
      expect(items.filter((item) => item === 'earlier').length).to.equal(1);

      // The same event again, this time down the audit socket: the history
      // row already carries that id, so it must not become a second row.
      el.ingest('audit', {
        type: 'audit_event',
        timestamp: historyGroup.primary_event.timestamp,
        payload: {
          audit_log_id: historyGroup.primary_event.id,
          action: 'api_key_created',
          outcome: 'success',
        },
      });
      await el.updateComplete;
      expect(rowText(el).length).to.equal(2);
      restore();
      localStorage.removeItem('accessToken');
    });

    it('says nothing yet only when the account really is empty', async () => {
      localStorage.setItem('accessToken', 'test-token');
      const { restore, urls } = stubFetch([[]]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(
        () => !el.shadowRoot!.querySelector('.skeleton-row'),
        'the fill finishes'
      );
      expect(
        (el.shadowRoot!.querySelector('.empty')?.textContent || '').trim()
      ).to.equal('Nothing yet. Events appear here as agents work.');
      expect(el.shadowRoot!.querySelector('.earlier')).to.equal(null);
      // It asked the history before settling for the empty state.
      const audit = urls.filter((url) => url.includes('/audit-logs/grouped'));
      expect(audit.length).to.equal(2);
      restore();
      localStorage.removeItem('accessToken');
    });

    it('leaves the feed alone when audit is out of reach', async () => {
      // No `view_audit_logs`: the fill reads nothing, says nothing extra, and
      // the live rows are still the whole feed.
      localStorage.setItem('accessToken', 'test-token');
      const original = window.fetch;
      const urls: string[] = [];
      window.fetch = (async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        urls.push(url);
        if (url.includes('/audit-logs/grouped')) {
          return new Response(JSON.stringify({ detail: 'nope' }), {
            status: 403,
          });
        }
        return new Response(JSON.stringify({ users: [] }), { status: 200 });
      }) as typeof window.fetch;
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(
        () => !el.shadowRoot!.querySelector('.skeleton-row'),
        'the fill finishes'
      );
      expect(
        urls.filter((url) => url.includes('/audit-logs/grouped')).length
      ).to.equal(1);
      expect(el.shadowRoot!.querySelector('.empty')).to.not.equal(null);
      el.ingest('flow_executions', {
        execution_id: 'exec-1',
        flow_id: 'flow-1',
        type: 'status_update',
        timestamp: NOW,
        payload: { status: 'FAILED', flow_name: 'Merge Request Reviewer' },
      });
      await el.updateComplete;
      expect(rowText(el).length).to.equal(1);
      expect(el.shadowRoot!.querySelector('.earlier')).to.equal(null);
      window.fetch = original;
      localStorage.removeItem('accessToken');
    });

    it('prepends live rows and ignores the same event twice', async () => {
      const el = await feed();
      const message = {
        execution_id: 'exec-1',
        flow_id: 'flow-1',
        type: 'status_update',
        timestamp: NOW,
        payload: { status: 'FAILED' },
      };
      el.ingest('flow_executions', message);
      el.ingest('flow_executions', message);
      await el.updateComplete;
      expect(rowText(el).length).to.equal(1);
      expect(rowText(el)[0]).to.contain('Merge Request Reviewer failed');
      expect(rowText(el)[0]).to.contain('spacecode/preloop-ios !17');
      // The line opens the row; the run is one click further in, in the body.
      el.shadowRoot!.querySelector<HTMLButtonElement>(
        'button.row-text'
      )!.click();
      await el.updateComplete;
      const open = Array.from(
        el.shadowRoot!.querySelectorAll<HTMLAnchorElement>('.row-actions a')
      );
      expect(open[0].textContent!.trim()).to.equal('Open run');
      expect(open[0].getAttribute('href')).to.equal(
        '/console/flows/executions/exec-1'
      );
    });

    it('keeps the newest 30 rows and no more', async () => {
      const el = await feed();
      for (let index = 0; index < FEED_CAP + 5; index += 1) {
        el.ingest('gateway_activity', {
          type: 'model_gateway_call',
          timestamp: new Date(Date.now() - index * 1000).toISOString(),
          payload: {
            api_usage_id: `usage-${index}`,
            status_code: 500,
            model_alias: `model-${index}`,
          },
        });
      }
      await el.updateComplete;
      const rows = rowText(el);
      expect(rows.length).to.equal(FEED_CAP);
      expect(rows[0]).to.contain('model-0');
      expect(rows.join(' ')).to.not.contain('model-34');
    });

    it('opens the budget dialog instead of navigating', async () => {
      const el = await feed();
      el.ingest('budget_health', {
        type: 'budget_health_updated',
        timestamp: NOW,
        payload: {
          budget: { hard_limit_exceeded: true, account_limit_usd: 100 },
        },
      });
      await el.updateComplete;
      let opened = false;
      el.addEventListener('open-budget-limits', () => (opened = true));
      el.shadowRoot!.querySelector<HTMLButtonElement>(
        'button.row-text'
      )!.click();
      await el.updateComplete;
      const action = el.shadowRoot!.querySelector<HTMLButtonElement>(
        '.row-actions button'
      )!;
      expect(action.textContent!.trim()).to.equal('Change limits');
      action.click();
      expect(opened).to.equal(true);
      expect(rowText(el)[0]).to.contain('Daily budget hard limit reached');
      // A budget line has no audit event of its own to open.
      expect(el.shadowRoot!.querySelector('.row-actions a')).to.equal(null);
    });

    it('expands one row at a time, with the fields for its kind', async () => {
      localStorage.setItem('accessToken', 'test-token');
      const { restore } = stubFetch([
        [
          auditGroup(
            'tool_call',
            {
              id: 'expand-1',
              user_id: '00000000-0000-4000-8000-000000000001',
              resource_id: 'Bash',
              details: {
                managed_agent_name: 'Claude Code',
                mcp_server_name: 'shell',
                runtime_session_id: 'sess-12',
                duration_ms: 1400,
              },
              timestamp: NOW,
            },
            'failed'
          ),
          auditGroup(
            'approval_approved',
            {
              id: 'expand-2',
              resource_id: 'req-3',
              details: {
                tool_name: 'Bash',
                comment: 'fine by me',
                managed_agent_id: 'agent-9',
                managed_agent_name: 'Claude Code (laptop)',
                api_key_id: 'key-9',
              },
              timestamp: new Date(Date.now() - 60000).toISOString(),
            },
            'approved'
          ),
        ],
      ]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      el.auditWindow = {
        since: NOW,
        until: new Date(Date.parse(NOW) + 60000).toISOString(),
      };
      await waitUntil(() => rowText(el).length === 2, 'two rows');
      const toggles = () =>
        Array.from(
          el.shadowRoot!.querySelectorAll<HTMLButtonElement>('button.row-text')
        );
      expect(
        toggles().every((btn) => btn.getAttribute('aria-expanded') === 'false')
      ).to.equal(true);
      expect(el.shadowRoot!.querySelector('.row-body')).to.equal(null);

      toggles()[0].click();
      await el.updateComplete;
      expect(toggles()[0].getAttribute('aria-expanded')).to.equal('true');
      const body = el.shadowRoot!.querySelector('.row-body')!;
      expect(body.id).to.equal(toggles()[0].getAttribute('aria-controls'));
      const labels = Array.from(body.querySelectorAll('dt')).map((dt) =>
        dt.textContent!.trim()
      );
      expect(labels).to.include('When');
      expect(labels).to.include('Tool');
      expect(labels).to.include('Server');
      expect(labels).to.include('Session');
      const links = Array.from(
        body.querySelectorAll<HTMLAnchorElement>('.row-actions a')
      );
      expect(links.map((link) => link.textContent!.trim())).to.deep.equal([
        'Open session',
        'Open in audit',
      ]);
      expect(
        Object.fromEntries(new URL(links[1].href).searchParams)
      ).to.deep.equal({
        event: 'expand-1',
        user_id: '00000000-0000-4000-8000-000000000001',
        ...el.auditWindow,
      });

      // One at a time: opening the approval closes the tool call.
      toggles()[1].click();
      await el.updateComplete;
      expect(el.shadowRoot!.querySelectorAll('.row-body').length).to.equal(1);
      expect(toggles()[0].getAttribute('aria-expanded')).to.equal('false');
      const approval = el.shadowRoot!.querySelector('.row-body')!;
      const approvalLabels = Array.from(approval.querySelectorAll('dt')).map(
        (dt) => dt.textContent!.trim()
      );
      expect(approvalLabels).to.include('Decision');
      expect(approvalLabels).to.include('Comment');
      expect(approval.textContent).to.contain('fine by me');
      // Who asked, linked, above the facts about what they asked for.
      const attribution = approval.querySelector('attribution-line')!;
      expect(
        Array.from(attribution.shadowRoot!.querySelectorAll('a')).map((a) =>
          a.getAttribute('href')
        )
      ).to.deep.equal([
        '/console/agents/agent-9',
        '/console/settings/api-keys/key-9',
      ]);
      expect(
        attribution.shadowRoot!.textContent!.replace(/\s+/g, ' ')
      ).to.contain('Claude Code (laptop)');

      // Clicking the open row again closes it.
      toggles()[1].click();
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('.row-body')).to.equal(null);
      restore();
      localStorage.removeItem('accessToken');
    });

    it('folds a run of identical tool lines into one counted row', async () => {
      localStorage.setItem('accessToken', 'test-token');
      const repeated = Array.from({ length: 4 }, (_, index) =>
        auditGroup(
          'tool_call',
          {
            id: `fold-${index}`,
            resource_id: 'update_pull_request',
            details: { runtime_principal_name: 'Pull Request Reviewer' },
            timestamp: new Date(Date.now() - index * 1000).toISOString(),
          },
          'allow'
        )
      );
      const { restore } = stubFetch([
        [
          ...repeated,
          auditGroup(
            'tool_call',
            {
              id: 'other',
              resource_id: 'get_pull_request',
              details: { runtime_principal_name: 'Pull Request Reviewer' },
              timestamp: new Date(Date.now() - 9000).toISOString(),
            },
            'allow'
          ),
        ],
      ]);
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      await waitUntil(() => rowText(el).length === 2, 'four lines become one');
      expect(rowText(el)[0]).to.contain(
        'Pull Request Reviewer ran update_pull_request'
      );
      expect(rowText(el)[0]).to.contain('×4');
      expect(rowText(el)[1]).to.contain('get_pull_request');
      // Expanding a folded row lists every occurrence.
      el.shadowRoot!.querySelector<HTMLButtonElement>(
        'button.row-text'
      )!.click();
      await el.updateComplete;
      expect(el.shadowRoot!.querySelectorAll('.occurrence').length).to.equal(4);
      restore();
      localStorage.removeItem('accessToken');
    });

    it('says so when there is nothing, and always offers the audit page', async () => {
      const el = await feed();
      expect(
        (el.shadowRoot?.querySelector('.empty')?.textContent || '').trim()
      ).to.equal('Nothing yet. Events appear here as agents work.');
      const footer = el.shadowRoot?.querySelector('.footer a');
      expect((footer?.textContent || '').trim()).to.equal('View audit →');
      expect(footer?.getAttribute('href')).to.equal('/console/audit');
    });

    it('scrolls its list instead of growing the card', async () => {
      const el = await feed();
      for (let index = 0; index < FEED_CAP; index += 1) {
        el.ingest('gateway_activity', {
          type: 'model_gateway_call',
          timestamp: new Date(Date.now() - index * 1000).toISOString(),
          payload: {
            api_usage_id: `scroll-${index}`,
            status_code: 500,
            model_alias: `model-${index}`,
          },
        });
      }
      await el.updateComplete;
      const list = el.shadowRoot!.querySelector<HTMLElement>('.rows')!;
      const styles = getComputedStyle(list);
      expect(styles.overflowY).to.equal('auto');
      // A card nobody has lifted the stop on stays at 360px, whatever the
      // viewport. Overview is the page that lifts it.
      expect(styles.maxHeight).to.equal('360px');
      expect(list.clientHeight).to.be.at.most(360);
      expect(list.scrollHeight).to.be.greaterThan(list.clientHeight);
    });

    it('lets a column that bounds it lift the stop', async () => {
      const el = await feed();
      // A parent that both lifts the stop and hands the card a height owns
      // the list. The stop would only leave part of that height empty.
      el.style.setProperty('--activity-feed-list-max-height', 'none');
      el.style.height = '640px';
      for (let index = 0; index < FEED_CAP; index += 1) {
        el.ingest('gateway_activity', {
          type: 'model_gateway_call',
          timestamp: new Date(Date.now() - index * 1000).toISOString(),
          payload: {
            api_usage_id: `lift-${index}`,
            status_code: 500,
            model_alias: `model-${index}`,
          },
        });
      }
      await el.updateComplete;
      const list = el.shadowRoot!.querySelector<HTMLElement>('.rows')!;
      expect(getComputedStyle(list).maxHeight).to.equal('none');
      // The list takes the height the column gave it, not its own stop, and
      // it is still the one thing that scrolls when the rows outgrow it.
      expect(list.clientHeight).to.be.greaterThan(360);
      expect(getComputedStyle(list).overflowY).to.equal('auto');
    });

    it('holds the read position when a row arrives above it', async () => {
      const el = await feed();
      // The rail hands the card a height; here the test does.
      el.style.height = '200px';
      for (let index = 0; index < 20; index += 1) {
        el.ingest('gateway_activity', {
          type: 'model_gateway_call',
          timestamp: new Date(Date.now() - (index + 10) * 60000).toISOString(),
          payload: {
            api_usage_id: `hold-${index}`,
            status_code: 500,
            model_alias: `model-${index}`,
          },
        });
      }
      await el.updateComplete;
      const list = el.shadowRoot!.querySelector<HTMLElement>('.rows')!;
      list.scrollTop = 60;
      const before = list.scrollTop;
      expect(before).to.equal(60);
      el.ingest('flow_executions', {
        execution_id: 'exec-1',
        flow_id: 'flow-1',
        type: 'status_update',
        timestamp: new Date().toISOString(),
        payload: { status: 'FAILED' },
      });
      await el.updateComplete;
      expect(list.scrollTop).to.be.greaterThan(before);
    });

    it('gives each tone its own dot', async () => {
      const el = await feed();
      const now = Date.now();
      el.ingest('flow_executions', {
        execution_id: 'exec-9',
        type: 'status_update',
        timestamp: new Date(now).toISOString(),
        payload: { status: 'SUCCEEDED', flow_name: 'Nightly sweep' },
      });
      el.ingest('approvals', {
        type: 'approval_created',
        approval_request_id: 'req-2',
        tool_name: 'Bash',
        timestamp: new Date(now - 1000).toISOString(),
      });
      el.ingest('gateway_activity', {
        type: 'model_gateway_call',
        timestamp: new Date(now - 2000).toISOString(),
        payload: {
          api_usage_id: 'u-9',
          status_code: 502,
          model_alias: 'gpt-5',
        },
      });
      el.ingest('runtime_sessions', {
        type: 'runtime_session_created',
        timestamp: new Date(now - 3000).toISOString(),
        payload: {
          runtime_session_id: 's-9',
          runtime_principal_name: 'Hermes',
        },
      });
      await el.updateComplete;
      const tones = Array.from(el.shadowRoot!.querySelectorAll('.dot')).map(
        (dot) => dot.className.replace('dot ', '')
      );
      expect(tones).to.eql(['success', 'warning', 'danger', 'neutral']);
    });
  });

  /**
   * The rail bounds the list, so a full feed always overflows. Without a
   * count in the footer the card read as broken rather than scrollable: no
   * visible scrollbar, and a row clipped mid-line as the only hint.
   */
  describe('overflow footer', () => {
    function ingestSessions(el: ActivityFeed, count: number): void {
      for (let index = 0; index < count; index += 1) {
        el.ingest('runtime_sessions', {
          type: 'runtime_session_created',
          timestamp: new Date(Date.now() - index * 60000).toISOString(),
          payload: {
            runtime_session_id: `sess-${index}`,
            runtime_principal_name: `Agent ${index}`,
          },
        });
      }
    }

    it('counts the rows below the fold', async () => {
      const el = await fixture<ActivityFeed>(
        html`<activity-feed
          style="--activity-feed-list-max-height: 90px;"
        ></activity-feed>`
      );
      ingestSessions(el, 8);
      await el.updateComplete;
      await waitUntil(
        () => Boolean(el.shadowRoot!.querySelector('.footer .more')),
        'overflow count never rendered'
      );

      const more = el.shadowRoot!.querySelector('.footer .more')!;
      expect(more.textContent!.trim()).to.match(/^\d+ more$/);
      const hidden = Number(more.textContent!.trim().split(' ')[0]);
      expect(hidden).to.be.greaterThan(0);
      expect(hidden).to.be.lessThan(8);
      expect(el.shadowRoot!.querySelector('.footer a')!.textContent).to.contain(
        'View audit'
      );
    });

    it('measures after the frame, not inside the update cycle', async () => {
      const el = await fixture<ActivityFeed>(
        html`<activity-feed
          style="--activity-feed-list-max-height: 90px;"
        ></activity-feed>`
      );
      ingestSessions(el, 8);
      await el.updateComplete;
      await waitUntil(
        () => Boolean(el.shadowRoot!.querySelector('.footer .more')),
        'overflow count never rendered'
      );
      while (el.isUpdatePending) await el.updateComplete;

      // One more row changes the count. The count is a @state, so writing it
      // from updated() left the element dirty the moment the update finished,
      // which is a second render pass per feed event plus Lit's "scheduled an
      // update after an update completed" warning in dev.
      ingestSessions(el, 9);
      await el.updateComplete;
      expect(el.isUpdatePending).to.equal(false);
    });

    it('coalesces scroll through scheduleMeasure', async () => {
      const el = await fixture<ActivityFeed>(
        html`<activity-feed
          style="--activity-feed-list-max-height: 90px;"
        ></activity-feed>`
      );
      ingestSessions(el, 8);
      await el.updateComplete;
      await waitUntil(
        () => Boolean(el.shadowRoot!.querySelector('.footer .more')),
        'overflow count never rendered'
      );

      const schedule = sinon.spy(el as any, 'scheduleMeasure');
      const measure = sinon.spy(el as any, 'measureBelowFold');
      try {
        el.shadowRoot!.querySelector('.rows')!.dispatchEvent(
          new Event('scroll')
        );
        expect(schedule.called).to.equal(true);
        expect(measure.called).to.equal(false);
      } finally {
        schedule.restore();
        measure.restore();
      }
    });

    it('says nothing when the list fits', async () => {
      const el = await fixture<ActivityFeed>(
        html`<activity-feed></activity-feed>`
      );
      ingestSessions(el, 2);
      await el.updateComplete;
      await el.updateComplete;

      expect(el.shadowRoot!.querySelector('.footer .more')).to.not.exist;
    });
  });

  describe('outcomeLabel', () => {
    it('turns a status enum into a word a reader recognises', () => {
      expect(outcomeLabel('success')).to.equal('Succeeded');
      expect(outcomeLabel('SUCCESS')).to.equal('Succeeded');
      expect(outcomeLabel('error')).to.equal('Failed');
      expect(outcomeLabel('budget_denied')).to.equal('Budget denied');
      expect(outcomeLabel('timeout')).to.equal('Timed out');
    });

    it('humanises an enum it does not know and skips an empty one', () => {
      // Better a readable guess than a raw token: an unknown value still
      // reads as English rather than as snake_case.
      expect(outcomeLabel('rate_limited')).to.equal('Rate limited');
      expect(outcomeLabel('')).to.equal('');
      expect(outcomeLabel(null)).to.equal('');
      expect(outcomeLabel(undefined)).to.equal('');
    });
  });
});

describe('activity-feed: count this as work', () => {
  const toolCall = auditGroup('tool_call', {
    id: 'audit-send-1',
    resource_id: 'send_email',
    details: {
      managed_agent_name: 'Mail agent',
      mcp_server_name: 'mail',
      runtime_session_id: 'sess-1',
    },
    timestamp: NOW,
  });

  function stubWithDraft(): { urls: string[]; restore: () => void } {
    const original = window.fetch;
    const urls: string[] = [];
    window.fetch = (async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      urls.push(url);
      const reply = (body: unknown) =>
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.includes('/audit-logs/grouped')) {
        return reply({ groups: [toolCall], total: 1, skip: 0, limit: 50 });
      }
      if (url.includes('/outcomes/definitions/draft')) {
        return reply({
          name: 'Send email',
          unit_label: 'send_email calls',
          matcher: {
            type: 'tool_call',
            server_name: 'mail',
            tool_name: 'send_email',
            argument_filters: {},
          },
          dedupe_key: 'call',
          candidate_arguments: { template: 'invoice' },
        });
      }
      if (url.includes('/projects')) return reply([]);
      return reply({ users: [] });
    }) as typeof window.fetch;
    return { urls, restore: () => (window.fetch = original) };
  }

  async function openRow(canDefine: boolean): Promise<ActivityFeed> {
    const el = await fixture<ActivityFeed>(
      html`<activity-feed .canDefineOutcomes=${canDefine}></activity-feed>`
    );
    await waitUntil(() => rowText(el).length === 1, 'one row');
    el.shadowRoot!.querySelector<HTMLButtonElement>('button.row-text')!.click();
    await el.updateComplete;
    return el;
  }

  beforeEach(() => localStorage.setItem('accessToken', 'test-token'));
  afterEach(() => localStorage.removeItem('accessToken'));

  it('links the exact activity entry only for tool managers', async () => {
    const { restore } = stubWithDraft();
    try {
      const feed = await openRow(false);
      const link = () =>
        feed.shadowRoot!.querySelector<HTMLAnchorElement>(
          'a[href*="from_activity"]'
        );
      expect(link()).to.be.null;
      feed.canManageTools = true;
      await feed.updateComplete;
      expect(new URL(link()!.href).searchParams.get('from_activity')).to.equal(
        'audit-send-1'
      );
    } finally {
      restore();
    }
  });

  it('offers the action only to a viewer who may define outcomes', async () => {
    // AC 23. Protects the permission gate; rejects a button that would end
    // in a 403 for a viewer without manage_budgets.
    const { restore } = stubWithDraft();
    try {
      const viewer = await openRow(false);
      expect(
        viewer.shadowRoot!.querySelector('[data-testid="count-as-work"]')
      ).to.equal(null);
      const admin = await openRow(true);
      const actions = Array.from(
        admin.shadowRoot!.querySelectorAll('.row-actions > *')
      ).map((node) => (node.textContent || '').trim());
      // Before "Open in audit", as the spec places it.
      expect(actions.indexOf('Count this as work')).to.be.lessThan(
        actions.indexOf('Open in audit')
      );
    } finally {
      restore();
    }
  });

  it('asks for the draft of this event and opens the dialog prefilled', async () => {
    // AC 23. Protects the hand-off: the draft is requested with the row's
    // audit event id and the dialog shows its tool and server; rejects a
    // dialog opened empty or on another event.
    const { urls, restore } = stubWithDraft();
    try {
      const el = await openRow(true);
      el.shadowRoot!.querySelector<HTMLButtonElement>(
        '[data-testid="count-as-work"]'
      )!.click();
      await el.updateComplete;
      const dialog = el.shadowRoot!.querySelector('outcome-definition-dialog')!;
      expect(dialog).to.exist;
      await waitUntil(
        () =>
          (dialog.shadowRoot?.querySelector('sl-input[name="tool"]') as any)
            ?.value === 'send_email',
        'tool prefilled'
      );
      expect(
        urls.some((url) =>
          url.includes(
            '/api/v1/outcomes/definitions/draft?audit_event_id=audit-send-1'
          )
        )
      ).to.equal(true);
      const server = dialog.shadowRoot!.querySelector(
        'sl-input[name="server"]'
      ) as any;
      expect(server.value).to.equal('mail');
    } finally {
      restore();
    }
  });
});

describe('feedCategory', () => {
  const base = {
    id: 'e1',
    at: '2026-11-01T00:00:00Z',
    text: '',
  } as const;

  it('keeps a successful flow run out of Work: it may have delivered nothing', () => {
    expect(
      feedCategory({
        ...base,
        kind: 'execution',
        tone: 'success',
        subject: { id: 'run-1' } as any,
      } as any)
    ).to.equal('activity');
  });

  it('counts a pull request update as work', () => {
    expect(
      feedCategory({
        ...base,
        kind: 'tool',
        tone: 'success',
        foldKey: 'tool:ran:update_pull_request',
        entity: 'update_pull_request',
      } as any)
    ).to.equal('work');
  });
});
