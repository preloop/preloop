import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { render } from 'lit';

import { setConsoleSession } from '../../console-session';
import {
  endTestSession,
  startTestSession,
} from '../../test-helpers/console-session';
import './audit-view';
import type { AuditView } from './audit-view';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { fleetExtensionFindings } from '../../test-helpers/fleet-extension-findings';

describe('AuditView', () => {
  let fetchStub: sinon.SinonStub;
  let wsSubscribeStub: sinon.SinonStub;
  let wsConnectStub: sinon.SinonStub;
  let wsCallback: ((message: any) => void) | null = null;

  it('names the upstream member, service or missing assignment in the row and details', () => {
    const view = document.createElement('audit-view') as any;
    const container = document.createElement('div');
    view._userMap.set('reader', { username: 'Reader' });
    for (const [identity, label] of [
      [{ mode: 'member', user_id: 'reader' }, 'Reader'],
      [{ source: 'member', owner_id: 'reader' }, 'Member · Reader'],
      [
        {
          source: 'assigned_member',
          owner_id: 'reader',
          assignment_id: 'assignment',
        },
        'Assigned member · Reader · assignment assignme',
      ],
      [{ source: 'agent_owned', owner_id: 'worker' }, 'Agent · worker'],
      [{ source: 'key_owned', owner_id: 'worker' }, 'API key · worker'],
      [
        { source: 'agent_owned', owner_id: 'worker', credential_kind: 'key' },
        'Agent · worker · Dedicated API key',
      ],
      [
        { source: 'key_owned', owner_id: 'worker', credential_kind: 'key' },
        'API key · worker · Dedicated API key',
      ],
      [{ source: 'shared', owner_id: 'reports' }, 'Shared · reports'],
      [
        { source: 'none', state: 'consent_required' },
        'None · consent required',
      ],
      [{ mode: 'service', connection_id: '123456789' }, 'Service 12345678'],
      [
        { mode: 'per_member', state: 'assignment_required' },
        'None · assignment required',
      ],
    ] as const) {
      const details = { tool_name: 'lookup', upstream_identity: identity };
      render(
        view._renderGroup({
          outcome: 'executed',
          primary_event: {
            id: 'e',
            action: 'tool_call',
            timestamp: new Date().toISOString(),
            details,
          },
          sub_events: [],
        }),
        container
      );
      expect(container.textContent).to.contain('Upstream · ' + label);
      render(view._renderEventDetails(details), container);
      expect(container.textContent).to.contain('Upstream identity');
      expect(container.textContent).to.contain(label);
    }
  });

  it('claims no timeout for a prompt Claude Code also asked in its terminal', () => {
    const view = document.createElement('audit-view') as any;
    const container = document.createElement('div');
    const rule = { asked_locally_on_expiry: true };
    for (const [local, label] of [
      [rule, 'Not answered in Preloop'],
      [
        {
          ...rule,
          local_run: { at: '2026-12-01T10:00:00Z', status: 'failed' },
        },
        'Allowed in the terminal',
      ],
      [{}, 'Not answered'],
    ] as const) {
      render(
        view.eventBadge({
          status: 'expired',
          decision: 'expired',
          details: {},
          approval: { rule: local },
        }),
        container
      );
      expect(container.textContent!.trim()).to.equal(label);
    }
    // Classic groups the same records.
    const event = (id: string, action: string, details: object) => ({
      id,
      action,
      status: 'expired',
      resource_id: 'Bash',
      timestamp: '2026-12-01T10:00:00Z',
      details,
    });
    for (const [asked_locally, words] of [
      [true, 'Not answered in Preloop'],
      [undefined, 'Not answered'],
    ] as const) {
      render(
        view._renderGroup({
          outcome: 'expired',
          primary_event: event('e', 'tool_call', { asked_locally }),
          sub_events: [event('s', 'approval_expired', { asked_locally })],
        }),
        container
      );
      expect(
        container.textContent!.includes('Not answered in Preloop')
      ).to.equal(!!asked_locally);
      expect(container.textContent).to.include(words);
    }
  });

  it('says when an approved call has not run', () => {
    const view = document.createElement('audit-view') as any;
    const container = document.createElement('div');
    for (const [facts, label] of [
      [{ awaiting_poll: true }, 'Approved, not run yet'],
      [{ did_not_run: true }, 'Approved, did not run'],
      [{}, 'Approved'],
    ] as const) {
      render(
        view.eventBadge({
          action: 'tool_call',
          status: 'pending_approval',
          details: {},
          approval: { status: 'approved', ...facts },
        }),
        container
      );
      expect(container.textContent!.trim()).to.equal(label);
    }
  });

  it('names the recorded step or choice on all six rollout Audit rows', () => {
    const view = document.createElement('audit-view') as any;
    const container = document.createElement('div');
    for (const [action, resource_type, resource_id, title] of [
      [
        'plan_step_handed_off',
        'console_plan_step',
        'agents',
        'Plan step handed off · Onboard agents',
      ],
      [
        'plan_step_handed_back',
        'console_plan_step',
        'controls',
        'Plan step handed back · Controls',
      ],
      [
        'plan_step_skipped',
        'console_plan_step',
        'review',
        'Plan step skipped · First flow, code review',
      ],
      [
        'plan_step_restored',
        'console_plan_step',
        'reports',
        'Plan step restored · Reports',
      ],
      [
        'console_outcome_chosen',
        'console_outcome',
        'team',
        'Console outcome chosen · Roll out to a team',
      ],
      [
        'console_outcome_removed',
        'console_outcome',
        'review',
        'Console outcome removed · Review every pull request',
      ],
      ['plan_step_restored', 'console_plan_step', null, 'Plan step restored'],
    ]) {
      render(
        view._renderGroup({
          outcome: 'success',
          primary_event: {
            id: 'event-1',
            action,
            resource_type,
            resource_id,
            timestamp: '2026-12-01T10:00:00Z',
            details: {},
          },
          sub_events: [],
        }),
        container
      );
      expect(container.querySelector('.primary-label')!.textContent).to.equal(
        title
      );
    }
  });

  it('shows the statement list before the query', () => {
    const view = document.createElement('audit-view') as any;
    const container = document.createElement('div');
    render(
      view._renderEventDetails({
        tool_args: { query: 'UPDATE t SET x = 1' },
        sql_inspection: {
          complete: true,
          statements: [{ kind: 'UPDATE', relations: ['t'] }],
        },
      }),
      container
    );
    const text = container.textContent || '';
    expect(text).to.contain('Statements');
    expect(container.querySelector('code')?.textContent).to.equal('UPDATE t');
    expect(text.indexOf('Statements')).to.be.lessThan(
      text.indexOf('Arguments')
    );
  });

  it('shows visible inspected requests above the stored arguments', () => {
    const view = document.createElement('audit-view') as any;
    const container = document.createElement('div');
    const details = {
      tool_args: { code: 'example' },
      code_inspection: {
        complete: false,
        requests: [{ method: 'PUT', path: '/zones/demo', resolved: true }],
      },
    };
    render(view._renderEventDetails(details), container);
    const content = container.textContent || '';
    expect(container.querySelector('approval-request-content')).to.exist;
    expect(content).to.contain('PUT /zones/demo');
    expect(content).to.contain(
      'Preloop could not work out every request in this code, so read it before approving.'
    );
    render(
      view._renderEventDetails({
        ...details,
        code_inspection: {
          ...details.code_inspection,
          reason: 'computed call on line 4',
        },
      }),
      container
    );
    expect(
      container.querySelector('details:not([open])')?.textContent
    ).to.contain('computed call on line 4');
    expect(content.indexOf('Requests')).to.be.lessThan(
      content.indexOf('Arguments')
    );
    render(view._renderEventDetails({ tool_args: {} }), container);
    expect(container.textContent).not.to.contain('Requests');
  });

  it('draws a pending approval with the shared neutral treatment (#2814)', () => {
    const view = document.createElement('audit-view') as any;
    expect(view._getOutcomeBadge('pending_approval').variant).to.equal(
      'neutral'
    );
    expect(view._getOutcomeBadge('require_approval').variant).to.equal(
      'warning'
    );
  });

  it('names extension findings and their lifecycle from the audit snapshot', async () => {
    const findings = [
      ...fleetExtensionFindings,
      { ...fleetExtensionFindings[0], evidence: {} },
    ];
    const states = ['open', 'resolved', 'open', 'resolved'];
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (String(input).startsWith('/api/v1/audit-logs/grouped?')) {
        return new Response(
          JSON.stringify({
            groups: findings.map((finding, index) => ({
              correlation_id: null,
              outcome: 'success',
              primary_event: {
                id: `audit-extension-${index}`,
                account_id: 'account-1',
                user_id: null,
                action: 'configuration_change',
                resource_type: 'fleet_finding',
                resource_id: finding.id,
                status: 'success',
                timestamp: finding.opened_at,
                details: {
                  rule: finding.rule,
                  evidence: finding.evidence,
                  state: states[index],
                },
              },
              sub_events: [],
            })),
            total: findings.length,
            skip: 0,
            limit: 50,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response('[]', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    try {
      await waitUntil(() => !(element as any)._loading);
      await element.updateComplete;
      const labels = [
        ...element.shadowRoot!.querySelectorAll('.primary-label'),
      ].map((node) => node.textContent!.trim());
      expect(labels).to.deep.equal([
        'review-helper (skill): Unapproved · Finding open',
        'release-check (hook): Content changed · Finding resolved',
        'build-tools (plugin): Version outside constraint · Finding open',
        'Extension finding · Finding resolved',
      ]);
    } finally {
      element.remove();
    }
  });

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    wsCallback = null;
    wsSubscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake((_topic: string, cb: (message: any) => void) => {
        wsCallback = cb;
        return () => {
          wsCallback = null;
        };
      });
    wsConnectStub = sinon
      .stub(unifiedWebSocketManager, 'connect')
      .resolves(undefined as any);

    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();

      if (url === '/api/v1/audit-logs/actors') {
        return new Response(
          JSON.stringify([
            {
              id: 'user-1',
              username: 'alice',
              email: 'alice@example.com',
              full_name: 'Alice Example',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }

      if (url.startsWith('/api/v1/audit-logs/grouped?')) {
        return new Response(
          JSON.stringify({
            groups: [
              {
                correlation_id: null,
                outcome: 'created',
                primary_event: {
                  id: 'audit-1',
                  account_id: 'account-1',
                  user_id: 'user-1',
                  action: 'runtime_session_created',
                  resource_type: 'runtime_session',
                  resource_id: 'runtime-session-1',
                  status: 'created',
                  ip_address: null,
                  user_agent: null,
                  timestamp: '2026-03-10T10:00:00Z',
                  details: {
                    runtime_session_id: 'runtime-session-1',
                    session_reference: 'claude-session-42',
                    session_source_type: 'claude_code',
                    session_source_id: 'workspace-42',
                    runtime_principal_name: 'Claude Workspace',
                    api_key_name: 'Claude Workspace Token',
                  },
                },
                sub_events: [],
              },
              {
                correlation_id: 'corr-1',
                outcome: 'approved',
                primary_event: {
                  id: 'audit-2',
                  account_id: 'account-1',
                  user_id: 'user-1',
                  action: 'tool_call',
                  resource_type: 'tool',
                  resource_id: 'search',
                  status: 'executed',
                  ip_address: null,
                  user_agent: null,
                  timestamp: '2026-03-10T10:02:00Z',
                  details: {
                    tool_name: 'search',
                    tool_args: { query: 'deployment risk' },
                    duration_ms: 125,
                    correlation_id: 'corr-1',
                    runtime_session_id: 'runtime-session-1',
                    api_key_name: 'Claude Workspace Token',
                  },
                },
                sub_events: [
                  {
                    id: 'audit-3',
                    action: 'policy_allow',
                    status: 'allow',
                    timestamp: '2026-03-10T10:01:59Z',
                    details: {
                      decision: 'allow',
                      correlation_id: 'corr-1',
                      api_key_name: 'Claude Workspace Token',
                    },
                  },
                ],
              },
              {
                correlation_id: 'corr-pay',
                outcome: 'executed',
                primary_event: {
                  id: 'audit-pay-1',
                  account_id: 'account-1',
                  user_id: 'user-1',
                  action: 'tool_call',
                  resource_type: 'tool',
                  resource_id: 'pay',
                  status: 'executed',
                  ip_address: null,
                  user_agent: null,
                  timestamp: '2026-03-10T10:05:00Z',
                  amount_summary: ['amount 5.00 (sent as 500 cents)'],
                  details: {
                    tool_name: 'pay',
                    tool_args: { parameters: { amount: 500 }, to: 'Jill' },
                    runtime_principal_type: 'mcp_oauth',
                    runtime_principal_name:
                      'Notebook, signed in as Example member',
                    correlation_id: 'corr-pay',
                    api_key_name: 'Hermes Token',
                  },
                },
                sub_events: [
                  {
                    id: 'audit-pay-2',
                    action: 'policy_require_approval',
                    status: 'require_approval',
                    timestamp: '2026-03-10T10:05:01Z',
                    details: {
                      decision: 'require_approval',
                      correlation_id: 'corr-pay',
                      rule_description: 'Default Rule',
                    },
                  },
                  {
                    id: 'audit-pay-3',
                    action: 'approval_created',
                    status: 'created',
                    timestamp: '2026-03-10T10:05:02Z',
                    details: {
                      approval_id: 'apr-1',
                      correlation_id: 'corr-pay',
                      tool_name: 'pay',
                      timeout_seconds: 300,
                    },
                  },
                  {
                    id: 'audit-pay-4',
                    action: 'approval_notification_sent',
                    status: 'sent',
                    timestamp: '2026-03-10T10:05:03Z',
                    details: {
                      approval_id: 'apr-1',
                      correlation_id: 'corr-pay',
                      channel: 'email',
                      tool_name: 'pay',
                      sent_count: 1,
                      failed_count: 0,
                      skipped_count: 0,
                      recipient_user_ids: ['user-1'],
                      recipient_count: 1,
                    },
                  },
                  {
                    id: 'audit-pay-5',
                    action: 'approval_notification_sent',
                    status: 'no_devices',
                    timestamp: '2026-03-10T10:05:03Z',
                    details: {
                      approval_id: 'apr-1',
                      correlation_id: 'corr-pay',
                      channel: 'mobile_push',
                      tool_name: 'pay',
                      sent_count: 0,
                      failed_count: 0,
                      recipient_user_ids: ['user-1'],
                      recipient_count: 1,
                    },
                  },
                  {
                    id: 'audit-pay-6',
                    action: 'approval_approved',
                    status: 'approved',
                    timestamp: '2026-03-10T10:05:30Z',
                    details: {
                      approval_id: 'apr-1',
                      correlation_id: 'corr-pay',
                      approver_id: 'user-1',
                      reason: 'Looks fine',
                      tool_name: 'pay',
                    },
                  },
                  {
                    id: 'audit-pay-7',
                    action: 'approval_tool_executed',
                    status: 'executed',
                    timestamp: '2026-03-10T10:05:31Z',
                    details: {
                      approval_id: 'apr-1',
                      correlation_id: 'corr-pay',
                      tool_name: 'pay',
                      duration_ms: 234,
                      result_preview: 'Paid $50 to Jill',
                    },
                  },
                ],
              },
              {
                correlation_id: null,
                outcome: 'budget_denied',
                primary_event: {
                  id: 'audit-4',
                  account_id: 'account-1',
                  user_id: 'user-1',
                  action: 'model_gateway_request',
                  resource_type: 'model_gateway',
                  resource_id: 'openai/gpt-5',
                  status: 'budget_denied',
                  ip_address: null,
                  user_agent: null,
                  timestamp: '2026-03-10T10:03:00Z',
                  details: {
                    endpoint: '/openai/v1/responses',
                    endpoint_kind: 'responses',
                    status_code: 403,
                    requested_model: 'openai/gpt-5',
                    model_alias: 'openai/gpt-5',
                    provider_name: 'openai',
                    gateway_provider: 'preloop',
                    runtime_session_id: 'runtime-session-1',
                    api_key_name: 'Claude Workspace Token',
                    error_detail:
                      'Model gateway budget exceeded: account monthly limit reached',
                    error_type: 'budget_limit_exceeded',
                    budget: { hard_limit_exceeded: true, account_limit_usd: 5 },
                  },
                },
                sub_events: [],
              },
            ],
            total: 4,
            skip: 0,
            limit: 50,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }

      return new Response(
        JSON.stringify({ detail: `Unhandled request: ${url}` }),
        {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        }
      );
    });
  });

  afterEach(async () => {
    // Close toasts the Shoelace way. Pulling one out of the DOM leaves its
    // auto-hide timer running, and it throws later inside another test.
    await new Promise((resolve) => requestAnimationFrame(resolve));
    await Promise.all(
      Array.from(document.querySelectorAll('sl-alert')).map((alert) =>
        (alert as any).hide()
      )
    );
    fetchStub.restore();
    wsSubscribeStub.restore();
    wsConnectStub.restore();
    localStorage.clear();
  });

  describe('the new list', () => {
    let view: AuditView;
    const original = location.href;
    const login = (id: string, action: string, second: number) => ({
      id,
      action,
      user_id: 'u-1',
      resource_id: 'u-1',
      status: 'success',
      timestamp: `2026-12-01T10:00:0${second}Z`,
      details: null,
      retention: {},
    });

    afterEach(() => {
      view?.remove();
      endTestSession();
      history.replaceState(null, '', original);
    });

    const open = async (permissions: string[]) => {
      setConsoleSession({
        enabled: true,
        cache: startTestSession(true),
        permissions,
      });
      history.replaceState(null, '', '/console/audit');
      const items = [
        login('security', 'auth.login.succeeded', 1),
        login('activity', 'user.login', 0),
      ];
      fetchStub.callsFake(async (input: RequestInfo | URL) =>
        String(input).includes('/events/count')
          ? Response.json({ total: 2, matched: 2 })
          : String(input).includes('/events/')
            ? Response.json({ items, focus_at: null, nextCursor: null })
            : Response.json([])
      );
      view = document.createElement('audit-view') as AuditView;
      document.body.append(view);
      await view.updateComplete;
    };
    const asked = () =>
      fetchStub.getCalls().map((call: any) => String(call.args[0]));

    it('asks for nothing when the person may not read it', async () => {
      await open(['view_flows']);
      await waitUntil(() =>
        view.shadowRoot!.querySelector('permission-denied')
      );
      expect(
        asked().filter((url) => url.includes('/audit-logs'))
      ).to.deep.equal([]);
    });

    it('shows a sign-in once and opens both records', async () => {
      await open(['view_audit_logs']);
      const list = () =>
        view.shadowRoot!.querySelector('console-windowed-list') as any;
      await waitUntil(() => list()?.rows.length);
      expect(list().rows.map((row: any) => row.id)).to.deep.equal(['security']);
      const row = list().present(list().rows[0]);
      expect(row.name).to.equal('User signed in · 2 records');
      const holder = document.createElement('div');
      render(row.actions, holder);
      const second = [...holder.querySelectorAll('button')].find(
        (item) => item.textContent === 'Show the second record'
      )!;
      second.click();
      await waitUntil(() =>
        asked().some(
          (url) => url.includes('/events/group') && url.includes('activity')
        )
      );
    });
  });

  describe('create a rule from an audit call', () => {
    const back = '/console/audit?tool=lookup&tool=search';
    const original = location.href;
    const grants = ['manage_tools', 'view_audit_logs'];
    let view: AuditView;

    afterEach(() => {
      view?.remove();
      endTestSession();
      history.replaceState(null, '', original);
    });

    async function expand(
      modern: boolean,
      permissions: string[] | null = [
        ...grants,
        'manage_policies',
        'view_approvals',
      ]
    ): Promise<ShadowRoot> {
      const cache = startTestSession(modern);
      setConsoleSession({ enabled: modern, cache, permissions });
      history.replaceState(null, '', back + (modern ? '&event=decision' : ''));
      const call = {
        action: 'tool_call',
        resource_id: 'lookup',
        status: 'success',
        timestamp: '2026-12-01T10:00:00Z',
        retention: {},
      };
      const items = [
        {
          ...call,
          id: 'decision',
          action: 'policy_allow',
          details: { tool_args: {} },
        },
        { ...call, id: 'call/a+b', details: { tool_args: { limit: 1 } } },
        { ...call, id: 'legacy', details: { arguments: {} } },
        {
          ...call,
          id: 'sanitized',
          details: { tool_args: { value: '[REDACTED]' } },
        },
        {
          ...call,
          id: 'hidden',
          details: { tool_args: { value: 'Hidden' }, tool_args_redacted: true },
        },
        {
          ...call,
          id: 'masked',
          details: { tool_args: { nested: ['prefix [REDACTED:email]'] } },
        },
        {
          ...call,
          id: 'held',
          details: { tool_args: { _preloop_policy_held_args: true } },
        },
        {
          ...call,
          id: 'ref',
          details: { tool_args: { _preloop_reference: true } },
        },
        { ...call, id: 'missing', details: null },
        { ...call, id: '', details: { tool_args: {} } },
      ];
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const path = String(input);
        if (path.includes('/grouped?'))
          return Response.json({
            groups: items.map((primary_event) => ({
              primary_event,
              outcome: 'executed',
              sub_events: [],
            })),
            total: items.length,
          });
        if (path.includes('/events/count'))
          return Response.json({ total: items.length, matched: items.length });
        if (path.includes('/events/'))
          return Response.json({
            items,
            focus_at: call.timestamp,
            nextCursor: null,
          });
        return Response.json([]);
      });
      view = document.createElement('audit-view') as AuditView;
      document.body.append(view);
      const root = view.shadowRoot!;
      await waitUntil(
        () =>
          !!root.querySelector(
            modern ? '#selected-event article' : '.timeline-group'
          )
      );
      if (!modern) {
        expect(root.querySelector('a[href*="from_activity"]')).to.be.null;
        root
          .querySelectorAll<HTMLButtonElement>('.expand-toggle')
          .forEach((button) => button.click());
        await view.updateComplete;
      }
      return root;
    }

    for (const modern of [false, true]) {
      const frame = modern ? 'new console' : 'Classic';
      it(`links each reusable call and explains unavailable arguments in ${frame}`, async () => {
        const root = await expand(modern);
        const links = [
          ...root.querySelectorAll<HTMLAnchorElement>(
            'a[href*="from_activity"]'
          ),
        ];
        expect(
          links.map((link) =>
            new URL(link.href).searchParams.get('from_activity')
          )
        ).to.deep.equal(['call/a+b', 'legacy']);
        for (const link of links) {
          expect(link.textContent?.trim()).to.equal(
            'Create a rule from this call'
          );
          const url = new URL(link.href);
          expect(url.pathname).to.equal(
            modern ? '/console/rules/edit' : '/console/rule-editor'
          );
          expect(url.searchParams.get('back')).to.equal(
            location.pathname + location.search
          );
        }
        expect(
          root.textContent?.match(/Call arguments were redacted/g)
        ).to.have.length(3);
        expect(root.textContent).to.include('Only a reference');
        expect(
          root.textContent?.match(/original call arguments are unavailable/g)
        ).to.have.length(2);
      });

      it(`explains missing policy access before opening the editor in ${frame}`, async () => {
        const root = await expand(modern, grants);
        expect(root.querySelector('a[href*="from_activity"]')).to.be.null;
        expect(root.textContent).to.include('permission to manage rules');
      });

      it(`explains missing workflow access for direct writers in ${frame}`, async () => {
        const root = await expand(modern, [...grants, 'manage_policies']);
        expect(root.querySelector('a[href*="from_activity"]')).to.be.null;
        expect(root.textContent).to.include('permission to view approvals');
      });

      it(`allows the editor’s proposal path in ${frame}`, async () => {
        const root = await expand(modern, [
          ...grants,
          'view_policies',
          'view_tools',
        ]);
        expect(root.querySelector('a[href*="from_activity"]')).to.exist;
      });

      it(`allows rule creation without RBAC in ${frame}`, async () => {
        const root = await expand(modern, null);
        expect(root.querySelector('a[href*="from_activity"]')).to.exist;
      });

      for (const grant of grants) {
        // The new page shows no events at all without the audit permission.
        if (modern && grant !== 'view_audit_logs') continue;
        it(`hides links and reasons with only ${grant} in ${frame}`, async () => {
          const root = await expand(modern, [grant]);
          expect(root.querySelector('a[href*="from_activity"]')).to.be.null;
          expect(root.textContent).not.to.include('create a rule');
          expect(root.textContent).not.to.include('original call arguments');
        });
      }
    }
  });

  it('opens a linked page at its size and keeps paging in the URL', async () => {
    window.history.replaceState(null, '', '?page=2&size=50');
    const requested: string[] = [];
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.startsWith('/api/v1/audit-logs/grouped?')) {
        requested.push(url);
        return new Response(JSON.stringify({ groups: [], total: 240 }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('[]', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    await waitUntil(() => requested.length > 0, 'no timeline request');
    const first = new URL(requested[0], window.location.origin).searchParams;
    expect(first.get('skip')).to.equal('50');
    expect(first.get('limit')).to.equal('50');
    await waitUntil(() => (element as any)._total === 240, 'no total');

    (element as any)._goToPage(3);
    await waitUntil(() => requested.length > 1, 'no second request');
    const params = new URLSearchParams(window.location.search);
    expect(params.get('page')).to.equal('4');
    expect(params.get('size')).to.equal('50');
    (element as any)._setPageSize(100);
    await waitUntil(() => requested.length > 2, 'no third request');
    expect(new URLSearchParams(window.location.search).get('page')).to.equal(
      null
    );
    expect(new URLSearchParams(window.location.search).get('size')).to.equal(
      '100'
    );
    (element as any)._goToPage(1);
    await waitUntil(() => requested.length > 3, 'no fourth request');
    expect(new URLSearchParams(window.location.search).get('page')).to.equal(
      '2'
    );
    // Clearing filters starts over at page 1, and the address bar says so.
    (element as any)._clearFilters();
    expect(new URLSearchParams(window.location.search).get('page')).to.equal(
      null
    );
    element.remove();
    window.history.replaceState(null, '', window.location.pathname);
    localStorage.removeItem('preloop.table.audit-events');
  });

  it('shows a first-run empty state when no audit events exist', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.startsWith('/api/v1/audit-logs/grouped?')) {
        return new Response(
          JSON.stringify({ groups: [], total: 0, skip: 0, limit: 50 }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response('[]', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);

    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    await element.updateComplete;

    const content = (element.shadowRoot?.textContent || '').replace(
      /\s+/g,
      ' '
    );
    const state = element.shadowRoot?.querySelector('table-state');
    expect(state?.getAttribute('kind')).to.equal('empty');
    expect(state?.getAttribute('heading')).to.equal('No audit events yet');
    expect(state?.getAttribute('message')).to.contain(
      'Governed tool calls, approvals, and rule decisions are recorded here'
    );
    expect(content).to.not.contain('matching your filters');

    element.remove();
  });

  describe('when the timeline cannot be shown', () => {
    function groupedResponse(status: number, body: unknown) {
      return new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });
    }

    async function mount() {
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(
        () => !(element as any)._loading,
        'Audit view did not finish loading'
      );
      await element.updateComplete;
      return element;
    }

    it('shows a danger alert with Retry, not the empty state, when loading fails', async () => {
      let fail = true;
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/audit-logs/grouped?')) {
          return fail
            ? groupedResponse(500, { detail: 'boom' })
            : groupedResponse(200, { groups: [], total: 0 });
        }
        return groupedResponse(200, []);
      });

      const element = await mount();
      const alert = element.shadowRoot?.querySelector(
        'table-state[kind="error"]'
      );
      expect(alert, 'expected the error state').to.exist;
      expect(alert?.getAttribute('message')).to.contain(
        "Couldn't load audit events"
      );
      expect(element.shadowRoot?.querySelector('table-state[kind="empty"]')).to
        .not.exist;

      fail = false;
      const retry = alert?.querySelector('sl-button') as HTMLElement;
      expect(retry.textContent?.trim()).to.equal('Retry');
      retry.click();
      await waitUntil(
        () =>
          !(element as any)._loading &&
          !element.shadowRoot?.querySelector('table-state[kind="error"]'),
        'Retry did not reload'
      );
      await element.updateComplete;
      expect(element.shadowRoot?.querySelector('table-state[kind="empty"]')).to
        .exist;
      element.remove();
    });

    it('says no events match, with Clear filters, when a filter is active', async () => {
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/audit-logs/grouped?')) {
          return groupedResponse(200, { groups: [], total: 0 });
        }
        return groupedResponse(200, []);
      });

      const element = await mount();
      (element as any)._outcomeFilters = ['denied'];
      await (element as any)._loadTimeline();
      await element.updateComplete;

      const empty = element.shadowRoot?.querySelector('.empty-state');
      expect(empty?.getAttribute('kind')).to.equal('no-results');
      expect(empty?.getAttribute('heading')).to.equal(
        'No events match these filters.'
      );
      const clear = empty?.querySelector('sl-button') as HTMLElement;
      expect(clear.textContent?.trim()).to.equal('Clear filters');
      clear.click();
      await waitUntil(() => !(element as any)._loading);
      await element.updateComplete;
      expect((element as any)._outcomeFilters).to.deep.equal([]);
      expect(
        element.shadowRoot?.querySelector('table-state')?.getAttribute('kind')
      ).to.equal('empty');
      element.remove();
    });
  });

  it('attributes a denied shell call to its runtime principal', () => {
    const view = document.createElement('audit-view') as AuditView;
    expect(
      (view as any)._formatActorLabel({
        action: 'tool_call',
        status: 'denied',
        user_id: null,
        details: { runtime_principal_name: 'Example agent' },
      })
    ).to.equal('Example agent');
  });

  it('renders expandable runtime session events and API token attribution', async () => {
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);

    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    await element.updateComplete;

    const content = element.shadowRoot?.textContent || '';
    expect(
      element.shadowRoot
        ?.querySelector('view-header')
        ?.getAttribute('headerText')
    ).to.equal('Audit timeline');
    expect(content).to.contain('Runtime session started');
    expect(content).to.contain('search');
    expect(content).to.contain('Alice Example via Claude Workspace Token');

    const rows = Array.from(
      element.shadowRoot?.querySelectorAll('.primary-row') || []
    ) as HTMLElement[];
    rows[0].click();
    await element.updateComplete;

    const expandedContent = element.shadowRoot?.textContent || '';
    expect(expandedContent).to.contain('claude-session-42');
    expect(expandedContent).to.contain('Claude Workspace');
    expect(expandedContent).to.contain('Runtime Session Id');

    document.body.removeChild(element);
  });

  it('names the agent behind a call that no person made', () => {
    const element = document.createElement('audit-view') as AuditView;
    const label = (action: string, details: object) =>
      (element as any)._formatActorLabel({ user_id: null, action, details });
    expect(label('policy_allow', { managed_agent_name: 'Example' })).to.equal(
      'Example'
    );
    const agent = {
      runtime_principal_type: 'codex',
      runtime_principal_name: 'Example',
    };
    expect(label('runtime_session_created', agent)).to.equal('Example');
    expect(
      label('model_gateway_request', { ...agent, api_key_name: 'Key one' })
    ).to.equal('Example via Key one');
    expect(
      label('model_gateway_request', {
        runtime_principal_type: 'api_key',
        runtime_principal_name: 'Key one',
        api_key_name: 'Key one',
      })
    ).to.equal('API token Key one');
    expect(label('policy_allow', {})).to.equal('System');
  });

  // protects=an administrator's sign-in reset shows whom it affected and the
  // reason on the row; fails_when=only the action name is shown;
  // no_claim=server data is synthetic.
  it('shows the member and reason of a sign-in reset on its row', async () => {
    const element = document.createElement('audit-view') as AuditView;
    (element as any)._userMap.set('member-id', {
      full_name: 'Jane Doe',
      username: 'jane',
    });
    const label = (element as any)._getPrimaryLabel({
      action: 'account.member.sign_in_reset',
      resource_id: 'member-id',
      details: { target_user_id: 'member-id', reason: 'Lost phone' },
    });
    expect(label).to.equal('Sign-in reset for Jane Doe: Lost phone');
    expect(
      (element as any)._getPrimaryLabel({
        action: 'account.member.sign_in_reset',
        resource_id: 'member-id',
        details: {},
      })
    ).to.equal('Sign-in reset for Jane Doe');
  });

  it('opens an event from a keyboard-reachable button with aria-expanded', async () => {
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    await element.updateComplete;

    const toggle = element.shadowRoot?.querySelector(
      '.primary-row button.expand-toggle'
    ) as HTMLButtonElement;
    expect(toggle, 'expected an expand button on the row').to.exist;
    expect(toggle.getAttribute('aria-expanded')).to.equal('false');
    expect(toggle.getAttribute('aria-label')).to.contain('Details for');

    toggle.click();
    await element.updateComplete;
    // One click opens once: the row's own click handler must not undo it.
    expect(toggle.getAttribute('aria-expanded')).to.equal('true');
    expect(element.shadowRoot?.textContent).to.contain('claude-session-42');

    element.remove();
  });

  it('names every filter, so From and To can be told apart', async () => {
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    await element.updateComplete;

    const labels = Array.from(
      element.shadowRoot?.querySelectorAll(
        '.filter-bar sl-input, .filter-bar sl-select'
      ) ?? []
    ).map((control) => control.getAttribute('label'));
    expect(labels).to.deep.equal([
      'Tool',
      'Event type',
      'Outcome',
      'From date (UTC)',
      'Through date (UTC)',
      'Min cost ($)',
      'Max cost ($)',
    ]);
    element.remove();
  });

  it('shortens the ids in an expanded event and links the ones with a page', async () => {
    const sessionId = '11111111-2222-4333-8444-555555555555';
    const executionId = '99999999-8888-4777-8666-555555555555';
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/v1/audit-logs/actors') {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.startsWith('/api/v1/audit-logs/grouped?')) {
        return new Response(
          JSON.stringify({
            groups: [
              {
                correlation_id: null,
                outcome: 'executed',
                primary_event: {
                  id: 'audit-id-1',
                  account_id: 'account-1',
                  user_id: null,
                  action: 'tool_call',
                  resource_type: 'tool',
                  resource_id: 'search',
                  status: 'executed',
                  ip_address: null,
                  user_agent: null,
                  timestamp: '2026-03-10T10:00:00Z',
                  details: {
                    tool_name: 'search',
                    runtime_session_id: sessionId,
                    flow_execution_id: executionId,
                  },
                },
                sub_events: [],
              },
            ],
            total: 1,
            skip: 0,
            limit: 50,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response(JSON.stringify({ detail: url }), { status: 500 });
    });

    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    await element.updateComplete;

    const row = element.shadowRoot?.querySelector(
      '.primary-row'
    ) as HTMLElement;
    row.click();
    await element.updateComplete;

    const ids = Array.from(
      element.shadowRoot?.querySelectorAll('.id-value') || []
    );
    const texts = ids.map((node) => (node.textContent || '').trim());
    // Eight characters is enough to tell two ids apart in one event; the
    // whole thing is in the title and one click from the clipboard.
    expect(texts).to.deep.equal(['11111111', '99999999']);
    expect(
      ids.map((node) =>
        node.querySelector('sl-icon-button')?.getAttribute('label')
      )
    ).to.deep.equal(['Copy runtime session id', 'Copy flow execution id']);

    const links = ids.map((node) => node.querySelector('a'));
    expect(links[0]?.getAttribute('href')).to.equal(
      `/console/runtime-sessions?sessionId=${sessionId}`
    );
    expect(links[0]?.getAttribute('title')).to.equal(sessionId);
    expect(links[1]?.getAttribute('href')).to.equal(
      `/console/flows/executions/${executionId}`
    );

    document.body.removeChild(element);
  });

  describe('filter bar and rows (B-D1)', () => {
    async function mountLoaded() {
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(
        () => !(element as any)._loading,
        'Audit view did not finish loading'
      );
      await element.updateComplete;
      return element;
    }

    it('gives every filter the full width of the bar at 390px', async () => {
      await setViewport({ width: 390, height: 844 });
      const element = await mountLoaded();

      const bar = element.shadowRoot?.querySelector(
        '.filter-bar'
      ) as HTMLElement;
      const controls = Array.from(
        bar.querySelectorAll('sl-input, sl-select')
      ) as HTMLElement[];
      // Search, event type, outcomes, from, to, min $, max $.
      expect(controls.length).to.equal(7);

      const barWidth = bar.getBoundingClientRect().width;
      for (const control of controls) {
        const rect = control.getBoundingClientRect();
        expect(
          Math.abs(rect.width - barWidth),
          `${control.tagName} ${control.getAttribute('type') || ''} is not full width`
        ).to.be.lessThan(2);
        expect(
          Math.abs(rect.left - bar.getBoundingClientRect().left)
        ).to.be.lessThan(2);
      }

      element.remove();
      await setViewport({ width: 1280, height: 800 });
    });

    it('keeps the seven filters on one grid row on desktop', async () => {
      await setViewport({ width: 1280, height: 800 });
      const element = await mountLoaded();

      const bar = element.shadowRoot?.querySelector(
        '.filter-bar'
      ) as HTMLElement;
      const columns = getComputedStyle(bar)
        .gridTemplateColumns.split(' ')
        .filter(Boolean);
      expect(columns.length).to.equal(7);

      // One row: the seven controls share a vertical centre (they are
      // centre-aligned in the grid and a date input is a little taller).
      const centres = (
        Array.from(bar.querySelectorAll('sl-input, sl-select')) as HTMLElement[]
      ).map((control) => {
        const rect = control.getBoundingClientRect();
        return rect.top + rect.height / 2;
      });
      for (const centre of centres) {
        expect(Math.abs(centre - centres[0])).to.be.lessThan(2);
      }

      element.remove();
    });

    it('carries the outcome in a tint chip and leaves the row unruled', async () => {
      const element = await mountLoaded();

      const row = element.shadowRoot?.querySelector(
        '.timeline-group'
      ) as HTMLElement;
      const style = getComputedStyle(row);
      expect(style.borderLeftStyle).to.equal('none');
      expect(parseFloat(style.borderLeftWidth)).to.equal(0);

      const badges = Array.from(
        element.shadowRoot?.querySelectorAll('.timeline-group sl-badge') || []
      );
      expect(badges.length).to.be.greaterThan(0);
      for (const badge of badges) {
        expect(badge.classList.contains('status-chip')).to.equal(true);
        expect(badge.classList.contains('solid')).to.equal(false);
      }

      element.remove();
    });
  });

  describe('the page header and the approval filter (B-D2, B-D3)', () => {
    it('puts the title first and "56.3K events · LIVE" in the header meta', async () => {
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/audit-logs/grouped?')) {
          return new Response(
            JSON.stringify({ groups: [], total: 56316, skip: 0, limit: 50 }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response('[]', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(
        () => !(element as any)._loading,
        'Audit view did not finish loading'
      );
      await element.updateComplete;

      const header = element.shadowRoot?.querySelector('view-header');
      expect(header?.getAttribute('headerText')).to.equal('Audit timeline');
      // Nothing precedes the title any more: the count and LIVE are meta.
      expect(header?.querySelector('[slot="title-prefix"]')).to.equal(null);

      const meta = header?.querySelector('[slot="meta"]') as HTMLElement;
      expect(meta).to.exist;
      expect((meta.textContent || '').replace(/\s+/g, ' ').trim()).to.equal(
        '56.3K events · LIVE'
      );

      element.remove();
    });

    it('offers an "Approval decisions" event type and asks for the three approval actions', async () => {
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(
        () => !(element as any)._loading,
        'Audit view did not finish loading'
      );
      await element.updateComplete;

      const labels = Array.from(
        element.shadowRoot?.querySelectorAll('sl-select sl-option') || []
      ).map((option) => (option.textContent || '').trim());
      expect(labels).to.contain('Approval decisions');

      const params = (element as any)._timelineParams(0, 50) as URLSearchParams;
      expect(params.getAll('event_type')).to.deep.equal([]);

      (element as any)._eventTypeFilters = ['approval_decision', 'tool_call'];
      const filtered = (element as any)._timelineParams(
        0,
        50
      ) as URLSearchParams;
      expect(filtered.getAll('event_type')).to.deep.equal([
        'approval_approved',
        'approval_denied',
        'approval_expired',
        'tool_call',
      ]);

      element.remove();
    });
  });

  it('tells a model list refusal from a budget, old events too', () => {
    const view = document.createElement('audit-view') as any;
    const event = {
      action: 'model_gateway_request',
      status: 'budget_denied',
      details: { requested_model: 'example', error_type: 'model_not_allowed' },
    };
    const box = document.createElement('div');
    render(view.eventBadge(event), box);
    expect(box.textContent!.trim()).to.equal('Model not allowed');
    expect(view._getPrimaryLabel(event)).to.contain(
      'model not allowed: example'
    );
    render(view.eventBadge({ ...event, details: {} }), box);
    expect(box.textContent!.trim()).to.equal('Budget denied');
  });

  it('renders gateway request failures with readable labels and details', async () => {
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);

    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    await element.updateComplete;

    const rows = Array.from(
      element.shadowRoot?.querySelectorAll('.primary-row') || []
    ) as HTMLElement[];
    const gatewayRow = rows.find((row) =>
      row.textContent?.includes('budget denied: openai/gpt-5')
    );

    expect(gatewayRow).to.exist;
    expect(element.shadowRoot?.textContent || '').to.contain('Budget denied');

    gatewayRow?.click();
    await element.updateComplete;

    const expandedContent = element.shadowRoot?.textContent || '';
    expect(expandedContent).to.contain('Status Code');
    expect(expandedContent).to.contain('403');
    expect(expandedContent).to.contain('budget_limit_exceeded');
    expect(expandedContent).to.contain('Claude Workspace Token');

    document.body.removeChild(element);
  });

  it('renders the full approval lifecycle: notifications, decision, execution', async () => {
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);

    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    await element.updateComplete;

    const rows = Array.from(
      element.shadowRoot?.querySelectorAll('.primary-row') || []
    ) as HTMLElement[];
    const payRow = rows.find((row) => row.textContent?.includes('pay'));
    expect(payRow, 'pay row should be present').to.exist;
    expect(payRow!.textContent).to.contain('amount 5.00 (sent as 500 cents)');
    expect(payRow!.textContent).to.contain(
      'Notebook, signed in as Alice Example'
    );
    // The row says who decided and how long the call waited, in words.
    expect(
      payRow!.querySelector('.approval-phrase')?.textContent?.trim()
    ).to.equal('approved by Alice Example after 28s');
    const searchRow = rows.find((row) => row.textContent?.includes('search'));
    expect(
      searchRow!.querySelector('.exec-time')?.textContent?.trim()
    ).to.equal('125 ms');
    expect(searchRow!.querySelector('.approval-phrase')).to.not.exist;

    payRow?.click();
    await element.updateComplete;

    const expanded = element.shadowRoot?.textContent || '';
    expect(expanded).to.contain('Rule: require approval');
    expect(expanded).to.contain('Default Rule');
    expect(expanded).to.contain('Approval requested for pay');
    expect(
      Array.from(
        payRow!.closest('.timeline-group')!.querySelectorAll('.sub-actor')
      )
        .slice(0, 2)
        .map((node) => node.textContent?.trim())
    ).to.deep.equal(Array(2).fill('Notebook, signed in as Alice Example'));
    expect(
      element.shadowRoot!.querySelector('.story-summary')!.textContent
    ).to.contain('Notebook, signed in as Alice Example');
    expect(expanded).to.contain('Notified via Email');
    expect(expanded).to.contain('1 sent');
    expect(expanded).to.contain('Mobile push notification not delivered');
    expect(expanded).to.contain('no registered devices');
    expect(
      element.shadowRoot!.querySelector('.story-summary')!.textContent
    ).not.to.contain('mobile push');
    expect(expanded).to.contain('Approved by Alice Example');
    expect(expanded).to.contain('Looks fine');
    expect(expanded).to.contain('Tool pay executed successfully');
    expect(expanded).to.contain('Paid $50 to Jill');

    document.body.removeChild(element);
  });

  describe('the exact window and tools of an Overview link', () => {
    it('asks for the window to the instant and the named tools only', async () => {
      const before = window.location.pathname + window.location.search;
      window.history.replaceState(
        {},
        '',
        '/console/audit?event_type=tool_call&outcome=executed' +
          '&tool=create_issue&tool=create_pull_request' +
          '&since=2026-11-01T05:00:00.000Z&until=2026-12-01T05:00:00.000Z'
      );
      const timelineUrls = () =>
        fetchStub
          .getCalls()
          .map((call) => String(call.args[0]))
          .filter((url) => url.startsWith('/api/v1/audit-logs/grouped'));
      const element = document.createElement('audit-view') as AuditView;
      try {
        document.body.appendChild(element);
        await waitUntil(() => !(element as any)._loading, 'did not load');
        await element.updateComplete;

        const query = new URL(timelineUrls().at(-1)!, 'http://x').searchParams;
        expect(query.getAll('tool')).to.deep.equal([
          'create_issue',
          'create_pull_request',
        ]);
        expect(query.get('start_date')).to.equal('2026-11-01T05:00:00.000Z');
        // Half-open window, inclusive API bound: the last millisecond in it.
        expect(query.get('end_date')).to.equal('2026-12-01T04:59:59.999Z');
        // The day inputs show the window's UTC days.
        expect((element as any)._startDate).to.equal('2026-11-01');
        expect((element as any)._throughDate).to.equal('2026-12-01');
        const scope = element.shadowRoot!.querySelector(
          '[data-testid="audit-linked-scope"]'
        );
        expect(scope?.textContent).to.contain('Tools: create_issue');

        // The address keeps the window; editing a day drops it for days.
        (element as any)._syncFilterLocation();
        expect(
          new URLSearchParams(window.location.search).get('since')
        ).to.equal('2026-11-01T05:00:00.000Z');
        (element as any)._dropExactWindow();
        (element as any)._syncFilterLocation();
        const after = new URLSearchParams(window.location.search);
        expect(after.has('since')).to.equal(false);
        expect(after.get('start_date')).to.equal('2026-11-01');
      } finally {
        element.remove();
        window.history.replaceState({}, '', before);
      }
    });
  });

  describe('outcome_match from a link', () => {
    it('reads, forwards, keeps and clears "any of these outcomes"', async () => {
      const before = window.location.pathname + window.location.search;
      window.history.replaceState(
        {},
        '',
        '/console/audit?outcome=failed&outcome=deny&outcome_match=any'
      );
      const timelineUrls = () =>
        fetchStub
          .getCalls()
          .map((call) => String(call.args[0]))
          .filter((url) => url.startsWith('/api/v1/audit-logs/grouped'));
      const element = document.createElement('audit-view') as AuditView;
      try {
        document.body.appendChild(element);
        await waitUntil(() => !(element as any)._loading, 'did not load');
        await element.updateComplete;

        const first = new URL(timelineUrls().at(-1)!, 'http://x');
        expect(first.searchParams.getAll('outcome')).to.deep.equal([
          'failed',
          'deny',
        ]);
        expect(first.searchParams.get('outcome_match')).to.equal('any');
        const select = element.shadowRoot!.querySelector(
          'sl-select[label="Outcome"]'
        );
        expect(select?.getAttribute('help-text')).to.equal(
          'Rows with any of these'
        );

        // A filter change keeps it in the address.
        (element as any)._syncFilterLocation();
        expect(
          new URLSearchParams(window.location.search).get('outcome_match')
        ).to.equal('any');

        // Clearing the filters drops it, from the address and the request.
        const calls = timelineUrls().length;
        (element as any)._clearFilters();
        await waitUntil(
          () => timelineUrls().length > calls,
          'clearing did not reload'
        );
        expect(
          new URLSearchParams(window.location.search).has('outcome_match')
        ).to.equal(false);
        expect(timelineUrls().at(-1)).to.not.contain('outcome_match');
      } finally {
        element.remove();
        window.history.replaceState({}, '', before);
      }
    });
  });

  describe('the ?event= deep link', () => {
    let restoreUrl: () => void;

    function openWith(query: string): AuditView {
      const before = window.location.pathname + window.location.search;
      window.history.replaceState({}, '', `/console/audit${query}`);
      restoreUrl = () => window.history.replaceState({}, '', before);
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      return element;
    }

    afterEach(async () => {
      restoreUrl?.();
    });

    for (const { kind, endDate } of [
      { kind: 'next-midnight', endDate: '2026-02-01' },
      { kind: 'legacy same-day', endDate: '2026-01-31' },
    ]) {
      it(`restores a ${kind} bookmark as an inclusive UTC range`, async () => {
        const element = openWith(`?start_date=2026-01-31&end_date=${endDate}`);
        try {
          await waitUntil(() => !(element as any)._loading, 'did not load');
          const throughDate = element.shadowRoot!.querySelector(
            'sl-input[label="Through date (UTC)"]'
          ) as HTMLInputElement;
          expect(throughDate.value).to.equal('2026-01-31');
          const request = fetchStub
            .getCalls()
            .map((call) => String(call.args[0]))
            .find((url) => url.startsWith('/api/v1/audit-logs/grouped'));
          const params = new URL(request!, window.location.origin).searchParams;
          expect(params.get('start_date')).to.equal('2026-01-31T00:00:00.000Z');
          expect(params.get('end_date')).to.equal(
            '2026-01-31T23:59:59.999999Z'
          );
          (element as any)._syncFilterLocation();
          expect(new URLSearchParams(location.search).get('end_date')).to.equal(
            '2026-02-01'
          );
        } finally {
          element.remove();
        }
      });
    }

    it('restores actor and window on Back and removes them independently', async () => {
      const actor = '00000000-0000-4000-8000-000000000001';
      const element = openWith('?user_id=invalid');
      try {
        await waitUntil(() => !(element as any)._loading);
        const query = () =>
          new URL(
            fetchStub
              .getCalls()
              .map((call) => String(call.args[0]))
              .filter((url) => url.includes('/audit-logs/grouped?'))
              .at(-1)!,
            location.origin
          ).searchParams;
        expect(query().has('user_id')).to.equal(false);
        const saved =
          '/console/audit?event=audit-3&user_id=' +
          actor +
          '&since=2026-10-05T07:00:00Z&until=2026-10-12T07:00:00Z';
        history.replaceState({}, '', saved);
        window.dispatchEvent(new PopStateEvent('popstate'));
        await waitUntil(() => !(element as any)._loading);
        await element.updateComplete;
        expect(query().get('user_id')).to.equal(actor);
        expect(query().get('start_date')).to.equal('2026-10-05T07:00:00.000Z');
        expect(element.shadowRoot!.querySelector('.linked')).to.exist;
        element
          .shadowRoot!.querySelector('[data-testid="audit-actor-tag"]')!
          .dispatchEvent(new CustomEvent('sl-remove'));
        await waitUntil(() => !(element as any)._loading);
        expect(location.search).not.to.contain('user_id');
        expect(query().has('user_id')).to.equal(false);
        expect(query().has('end_date')).to.equal(true);
        history.replaceState({}, '', '/console/audit');
        window.dispatchEvent(new PopStateEvent('popstate'));
        await element.updateComplete;
        expect(element.shadowRoot!.querySelector('.linked-scope')).to.equal(
          null
        );
      } finally {
        element.remove();
      }
    });

    it('finds a later page inside a linked window without changing its bounds', async () => {
      const queries: URLSearchParams[] = [];
      fetchStub.callsFake(async (input: string) => {
        if (!input.includes('/grouped?')) return Response.json([]);
        const params = new URL(input, location.origin).searchParams;
        queries.push(params);
        const groups = Array.from({ length: 26 }, (_, index) => ({
          primary_event: {
            id: 'row-' + index,
            action: 'authentication',
            details: {},
            timestamp: '2026-10-06T12:00:00Z',
          },
          sub_events: [],
          outcome: 'success',
        }));
        const skip = Number(params.get('skip'));
        return Response.json({
          groups: groups.slice(skip, skip + Number(params.get('limit'))),
          total: groups.length,
        });
      });
      const element = openWith(
        '?event=row-25&size=25&since=2026-10-05T07:00:00Z&until=2026-10-12T07:00:00Z'
      );
      try {
        await waitUntil(() => !!element.shadowRoot!.querySelector('.linked'));
        expect(queries.map((q) => q.get('skip'))).to.deep.equal([
          '0',
          '0',
          '25',
        ]);
        expect(
          queries.every(
            (q) => q.get('start_date') === '2026-10-05T07:00:00.000Z'
          )
        ).to.equal(true);
        expect(location.search).to.contain('page=2');
      } finally {
        element.remove();
      }
    });

    it('expands, marks and holds the event the link asked for', async () => {
      // The id is a sub-event: the row that answers for it is its group.
      const element = openWith('?event=audit-3');
      await waitUntil(() => !(element as any)._loading, 'did not load');
      await element.updateComplete;

      const group = element.shadowRoot?.querySelector(
        '[data-group-key="corr-1"]'
      ) as HTMLElement;
      expect(group, 'the linked group renders').to.exist;
      expect(group.classList.contains('linked')).to.equal(true);
      expect((group.textContent || '').replace(/\s+/g, ' ')).to.contain(
        'Rule: Allow'
      );
      // Nothing else is opened on the operator's behalf.
      expect((element as any)._expandedGroups.size).to.equal(1);
      element.remove();
    });

    it('finds an older event and narrows the range to the day it happened', async () => {
      const older = {
        correlation_id: null,
        outcome: 'executed',
        primary_event: {
          id: 'audit-old',
          account_id: 'account-1',
          user_id: 'user-1',
          action: 'tool_call',
          resource_type: 'tool',
          resource_id: 'deploy',
          status: 'executed',
          ip_address: null,
          user_agent: null,
          timestamp: '2026-03-04T09:30:00Z',
          details: { tool_name: 'deploy', duration_ms: 12 },
        },
        sub_events: [],
      };
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url === '/api/v1/audit-logs/actors') {
          return new Response('[]', { status: 200 });
        }
        const body = (groups: unknown[]) =>
          new Response(
            JSON.stringify({
              groups,
              total: groups.length,
              skip: 0,
              limit: 50,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        if (url === '/api/v1/audit-logs/audit-old') {
          return new Response(JSON.stringify(older.primary_event), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        // The reload, once the day is known, puts it on the first page.
        if (url.includes('start_date=')) return body([older]);
        return body([]);
      });

      const element = openWith('?event=audit-old');
      await waitUntil(
        () =>
          !!element.shadowRoot?.querySelector('[data-group-key="audit-old"]'),
        'the older event was never reached'
      );
      await element.updateComplete;
      expect((element as any)._startDate).to.equal('2026-03-04');
      expect((element as any)._throughDate).to.equal('2026-03-04');
      const group = element.shadowRoot?.querySelector(
        '[data-group-key="audit-old"]'
      ) as HTMLElement;
      expect(group.classList.contains('linked')).to.equal(true);
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('limit=200')),
        'the focused endpoint should avoid the bounded page walk'
      ).to.equal(false);
      element.remove();
    });

    it('falls back to the grouped timeline when an older core returns 404', async () => {
      fetchStub.resetHistory();
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === '/api/v1/audit-logs/old-event') {
          return new Response('{}', { status: 404 });
        }
        return new Response(
          JSON.stringify({
            groups: [
              {
                correlation_id: null,
                primary_event: {
                  id: 'old-event',
                  timestamp: '2025-01-02T03:04:05Z',
                },
                sub_events: [],
              },
            ],
          }),
          { status: 200 }
        );
      });
      const element = document.createElement('audit-view') as AuditView;
      expect(await (element as any)._findEventTime('old-event')).to.equal(
        '2025-01-02T03:04:05Z'
      );
      expect(fetchStub.callCount).to.equal(2);
      expect(String(fetchStub.secondCall.args[0])).to.contain(
        '/audit-logs/grouped?'
      );
    });

    it('finds a non-UUID correlation id after detail validation returns 422', async () => {
      fetchStub.resetHistory();
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        if (String(input) === '/api/v1/audit-logs/correlation-example') {
          return new Response('{}', { status: 422 });
        }
        return new Response(
          JSON.stringify({
            groups: [
              {
                correlation_id: 'correlation-example',
                primary_event: {
                  id: '11111111-1111-4111-8111-111111111111',
                  timestamp: '2025-01-02T03:04:05Z',
                },
                sub_events: [],
              },
            ],
          }),
          { status: 200 }
        );
      });
      const element = document.createElement('audit-view') as AuditView;
      expect(
        await (element as any)._findEventTime('correlation-example')
      ).to.equal('2025-01-02T03:04:05Z');
      expect(fetchStub.callCount).to.equal(2);
      expect(String(fetchStub.secondCall.args[0])).to.contain(
        '/audit-logs/grouped?'
      );
    });

    for (const status of [401, 403, 422]) {
      it(`does not walk the timeline after detail status ${status} for a UUID`, async () => {
        fetchStub.resetHistory();
        fetchStub.resolves(new Response('{}', { status }));
        const element = document.createElement('audit-view') as AuditView;
        expect(
          await (element as any)._findEventTime(
            '11111111-1111-4111-8111-111111111111'
          )
        ).to.equal(null);
        expect(
          fetchStub
            .getCalls()
            .some((call) =>
              String(call.args[0]).startsWith('/api/v1/audit-logs/grouped?')
            )
        ).to.equal(false);
        // A 401 can attempt token refresh; neither refresh nor denial walks the corpus.
        if (status !== 401) expect(fetchStub.callCount).to.equal(1);
      });
    }

    it('says so, once, when the event is nowhere in range', async () => {
      const element = openWith('?event=audit-missing');
      await waitUntil(
        () => !!document.querySelector('sl-alert'),
        'no toast for a missing event'
      );
      expect(document.querySelector('sl-alert')?.textContent).to.contain(
        'Event not in the current range'
      );
      // The page is still a working audit page, not an error page.
      expect(
        element.shadowRoot?.querySelectorAll('.timeline-group').length
      ).to.be.greaterThan(0);
      element.remove();
    });

    it('copies a link that opens the row it was copied from', async () => {
      const written: string[] = [];
      const original = navigator.clipboard;
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: {
          writeText: async (text: string) => {
            written.push(text);
          },
        },
      });

      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => !(element as any)._loading, 'did not load');
      await element.updateComplete;

      const buttons = Array.from(
        element.shadowRoot?.querySelectorAll('.copy-link') || []
      ) as HTMLButtonElement[];
      expect(buttons.length).to.be.greaterThan(0);
      buttons[1].click();
      await element.updateComplete;
      expect(written[0]).to.equal(
        `${window.location.origin}/console/audit?event=audit-2`
      );
      // Copying a link is not opening a row.
      expect((element as any)._expandedGroups.size).to.equal(0);

      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: original,
      });
      element.remove();
    });
  });

  describe('DORA exports (#561)', () => {
    let clickedAnchors: HTMLAnchorElement[];
    let anchorClickStub: sinon.SinonStub;
    let createObjectURLStub: sinon.SinonStub;
    let revokeObjectURLStub: sinon.SinonStub;

    beforeEach(() => {
      clickedAnchors = [];
      // Stop the browser actually navigating on the synthetic download.
      anchorClickStub = sinon
        .stub(HTMLAnchorElement.prototype, 'click')
        .callsFake(function (this: HTMLAnchorElement) {
          clickedAnchors.push(this);
        });
      createObjectURLStub = sinon
        .stub(window.URL, 'createObjectURL')
        .returns('blob:export');
      revokeObjectURLStub = sinon.stub(window.URL, 'revokeObjectURL');
    });

    afterEach(() => {
      anchorClickStub.restore();
      createObjectURLStub.restore();
      revokeObjectURLStub.restore();
    });

    const mountView = async () => {
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(
        () => !(element as any)._loading,
        'Audit view did not finish loading'
      );
      await element.updateComplete;
      return element;
    };

    const exportButtons = (element: AuditView) =>
      Array.from(
        element.shadowRoot?.querySelectorAll(
          '[slot="main-column"] sl-button'
        ) || []
      ) as HTMLElement[];

    it('offers both exports in the header', async () => {
      const element = await mountView();
      const labels = exportButtons(element).map((button) =>
        (button.textContent || '').trim()
      );
      expect(labels).to.deep.equal(['Asset register', 'Incident candidates']);
      element.remove();
    });

    it('downloads the asset register with the filename the server chose', async () => {
      fetchStub
        .withArgs(sinon.match(/^\/api\/v1\/exports\/asset-register/))
        .resolves(
          new Response('record_type,asset_id\r\nagent,a-1\r\n', {
            status: 200,
            headers: {
              'Content-Type': 'text/csv',
              'Content-Disposition':
                'attachment; filename="preloop-asset-register-2026-03-15.csv"',
              'X-Preloop-Export-Sha256': 'abc123def4567890',
            },
          })
        );

      const element = await mountView();
      exportButtons(element)[0].click();

      await waitUntil(
        () => clickedAnchors.length === 1,
        'the register should have been downloaded'
      );
      const requested = fetchStub
        .getCalls()
        .map((call) => call.args[0] as string)
        .find((url) => url.startsWith('/api/v1/exports/asset-register'));
      expect(requested).to.contain('format=csv');
      expect(requested).to.contain('include_manifest=false');
      expect(clickedAnchors[0].download).to.equal(
        'preloop-asset-register-2026-03-15.csv'
      );
      element.remove();
    });

    it('exports the entire selected UTC day as a half-open incident period', async () => {
      fetchStub
        .withArgs(sinon.match(/^\/api\/v1\/exports\/incident-candidates/))
        .resolves(
          new Response('record_type,occurred_at\r\n', {
            status: 200,
            headers: { 'Content-Type': 'text/csv' },
          })
        );

      const element = await mountView();
      (element as any)._startDate = '2026-01-31';
      (element as any)._throughDate = '2026-01-31';
      await element.updateComplete;

      exportButtons(element)[1].click();
      await waitUntil(
        () => clickedAnchors.length === 1,
        'the candidates file should have been downloaded'
      );

      const requested = fetchStub
        .getCalls()
        .map((call) => call.args[0] as string)
        .find((url) => url.startsWith('/api/v1/exports/incident-candidates'));
      expect(requested).to.contain('include_manifest=false');
      expect(requested).to.contain('from=2026-01-31');
      expect(requested).to.contain('to=2026-02-01');
      element.remove();
    });

    it('reports the server error instead of saving an error page', async () => {
      fetchStub
        .withArgs(sinon.match(/^\/api\/v1\/exports\/asset-register/))
        .resolves(
          new Response(
            JSON.stringify({ detail: 'period is longer than 400 days' }),
            {
              status: 400,
              headers: { 'Content-Type': 'application/json' },
            }
          )
        );

      const element = await mountView();
      exportButtons(element)[0].click();

      await waitUntil(
        () => !!document.querySelector('sl-alert[variant="danger"]'),
        'a failure toast should appear'
      );
      expect(clickedAnchors.length, 'nothing should be saved').to.equal(0);
      element.remove();
    });
  });

  it('labels policy configuration changes with the policy name', async () => {
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    const label = (element as any)._getPrimaryLabel({
      action: 'configuration_change',
      resource_id: 'policy',
      details: {
        config_type: 'policy',
        action: 'version_deleted',
        old_value: { name: 'v2' },
      },
    });
    expect(label).to.equal('Policy file version deleted: v2');
    element.remove();
  });

  it('humanises an event type it has no title for (U-13)', async () => {
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    const label = (action: string) =>
      (element as any)._getPrimaryLabel({ action, details: {} });
    expect(label('api_key_created')).to.equal('API key created');
    expect(label('user.switch_account.in')).to.equal('User switch account in');
    element.remove();
  });

  describe('tool-name search and policy rows (#1136)', () => {
    const groupedCalls = () =>
      fetchStub
        .getCalls()
        .map((c) => String(c.args[0]))
        .filter((u) => u.startsWith('/api/v1/audit-logs/grouped?'));

    it('filters as the user types, after a short pause', async () => {
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(
        () => !(element as any)._loading,
        'Audit view did not finish loading'
      );
      await element.updateComplete;
      const before = groupedCalls().length;

      const input = element.shadowRoot?.querySelector(
        'sl-input[placeholder="Search tool name…"]'
      ) as HTMLInputElement;
      expect(input).to.exist;
      for (const value of ['d', 'de', 'deploy']) {
        input.value = value;
        input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
      }

      await waitUntil(
        () => groupedCalls().length > before,
        'typing should refetch the timeline without pressing Enter',
        { timeout: 2000 }
      );
      // Wait past the debounce window to make sure the burst was coalesced.
      await new Promise((r) => setTimeout(r, 400));
      const after = groupedCalls().slice(before);
      expect(after).to.have.length(1);
      expect(
        new URL(after[0], 'http://x').searchParams.get('tool_name')
      ).to.equal('deploy');

      element.remove();
    });

    it('drops a pending search when the filters are cleared', async () => {
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(
        () => !(element as any)._loading,
        'Audit view did not finish loading'
      );
      (element as any)._onToolSearchInput('dep');
      (element as any)._clearFilters();
      (element as any)._page = 2;
      await new Promise((r) => setTimeout(r, 400));
      expect((element as any)._page).to.equal(2);
      element.remove();
    });

    it('names the tool on policy deny and approval-required rows', async () => {
      const policyEvent = (id: string, action: string, status: string) => ({
        correlation_id: `corr-${id}`,
        outcome: status,
        primary_event: {
          id,
          account_id: 'account-1',
          user_id: 'user-1',
          action,
          resource_type: 'policy',
          resource_id: 'delete_repo',
          status,
          ip_address: null,
          user_agent: null,
          timestamp: '2026-03-10T10:00:00Z',
          details: {
            tool_name: 'delete_repo',
            decision: status,
            correlation_id: `corr-${id}`,
          },
        },
        sub_events: [],
      });
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/audit-logs/grouped?')) {
          return new Response(
            JSON.stringify({
              groups: [
                policyEvent('deny-1', 'policy_deny', 'deny'),
                policyEvent(
                  'approval-1',
                  'policy_require_approval',
                  'require_approval'
                ),
              ],
              total: 2,
              skip: 0,
              limit: 50,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response('[]', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(
        () => !(element as any)._loading,
        'Audit view did not finish loading'
      );
      await element.updateComplete;

      const labels = Array.from(
        element.shadowRoot?.querySelectorAll('.primary-label') || []
      ).map((el) => (el.textContent || '').trim());
      expect(labels).to.deep.equal([
        'Blocked by rule: delete_repo',
        'Approval required: delete_repo',
      ]);

      element.remove();
    });
  });

  it('subscribes to the audit websocket topic and refreshes on live events', async () => {
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);

    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    await element.updateComplete;

    expect(wsSubscribeStub.calledOnce, 'subscribe should be called once').to.be
      .true;
    expect(wsSubscribeStub.firstCall.args[0]).to.equal('audit');
    expect(wsConnectStub.calledOnce, 'connect should be called once').to.be
      .true;
    expect(wsCallback, 'callback should have been registered').to.not.be.null;

    const fetchCallsBefore = fetchStub
      .getCalls()
      .filter((c) =>
        (c.args[0] as string).startsWith('/api/v1/audit-logs/grouped?')
      ).length;

    wsCallback?.({
      type: 'audit_event',
      action: 'tool_call',
      status: 'executed',
    });
    await element.updateComplete;

    const liveIndicator = element.shadowRoot?.querySelector('.live-indicator');
    expect(liveIndicator, 'live indicator should render').to.exist;
    expect(
      liveIndicator?.classList.contains('pulsing'),
      'pulse class should be applied immediately on event'
    ).to.be.true;

    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .filter((c) =>
            (c.args[0] as string).startsWith('/api/v1/audit-logs/grouped?')
          ).length > fetchCallsBefore,
      'audit list should be refetched after live event',
      { timeout: 1500 }
    );

    document.body.removeChild(element);
  });

  describe('live refresh under steady traffic', () => {
    const sleep = (ms: number) =>
      new Promise<void>((resolve) => setTimeout(resolve, ms));

    const groupsFor = (id: string) => ({
      groups: [
        {
          correlation_id: null,
          outcome: 'created',
          primary_event: {
            id,
            action: 'runtime_session_created',
            status: 'created',
            timestamp: '2026-03-10T10:00:00Z',
            details: {},
          },
          sub_events: [],
        },
      ],
      total: 1,
      skip: 0,
      limit: 50,
    });

    /** A slow grouped endpoint that counts concurrency and numbers answers. */
    const slowGrouped = (
      latencyMs: number,
      labelFor?: (url: string) => string
    ) => {
      const stats = { started: 0, inFlight: 0, maxInFlight: 0 };
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/audit-logs/grouped?')) {
          stats.started += 1;
          const n = stats.started;
          stats.inFlight += 1;
          stats.maxInFlight = Math.max(stats.maxInFlight, stats.inFlight);
          await sleep(latencyMs);
          stats.inFlight -= 1;
          const label = labelFor ? labelFor(url) : `answer-${n}`;
          return new Response(JSON.stringify(groupsFor(label)), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response('[]', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
      return stats;
    };

    const spinnerShown = (element: AuditView) =>
      !!element.shadowRoot?.querySelector('.loading sl-spinner');
    const rowIds = (element: AuditView) =>
      (element as any)._groups.map((g: any) => g.primary_event.id);

    it('keeps rows on screen and one request in flight while events stream in', async function () {
      this.timeout(20000);
      // The reported loop: a slow endpoint and an event every 600 ms.
      const stats = slowGrouped(1500);
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => !(element as any)._loading, 'first load', {
        timeout: 3000,
      });
      await element.updateComplete;
      expect(rowIds(element)).to.deep.equal(['answer-1']);

      let spinnerSamples = 0;
      for (let i = 0; i < 8; i += 1) {
        wsCallback?.({ type: 'audit_event', action: 'model_gateway_request' });
        await sleep(600);
        await element.updateComplete;
        if (spinnerShown(element)) spinnerSamples += 1;
      }

      expect(
        spinnerSamples,
        'live refresh must not replace rows with a spinner'
      ).to.equal(0);
      expect(
        stats.maxInFlight,
        'at most one grouped request in flight'
      ).to.equal(1);
      // 4.8 s of events: a couple of coalesced refreshes, not one per event.
      expect(stats.started).to.be.within(2, 4);

      // The trailing refresh lands and its answer is rendered.
      await waitUntil(
        () =>
          stats.inFlight === 0 &&
          (element as any)._refreshTimer === null &&
          !(element as any)._liveRefreshInFlight,
        'settle',
        { timeout: 8000 }
      );
      await element.updateComplete;
      expect(rowIds(element)).to.deep.equal([`answer-${stats.started}`]);
      expect(spinnerShown(element)).to.equal(false);
      element.remove();
    });

    it('clears a permission error when a live refresh succeeds', async function () {
      this.timeout(10000);
      let calls = 0;
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/audit-logs/grouped?')) {
          calls += 1;
          if (calls === 1) {
            return new Response(JSON.stringify({ detail: 'Forbidden' }), {
              status: 403,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          return new Response(JSON.stringify(groupsFor('granted')), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response('[]', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => (element as any)._permissionError, 'first 403');
      wsCallback?.({ type: 'audit_event', action: 'tool_call' });
      await waitUntil(
        () => !(element as any)._permissionError,
        'live refresh should bring the list back',
        { timeout: 4000 }
      );
      expect(rowIds(element)).to.deep.equal(['granted']);
      element.remove();
    });

    /** A grouped endpoint that answers each call with the given status. */
    const groupedByCall = (statuses: number[]) => {
      let calls = 0;
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/audit-logs/grouped?')) {
          const status = statuses[Math.min(calls, statuses.length - 1)];
          calls += 1;
          const body =
            status === 200 ? groupsFor(`answer-${calls}`) : { detail: 'boom' };
          return new Response(JSON.stringify(body), {
            status,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response('[]', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
      return () => calls;
    };

    it('clears a load error when a live refresh succeeds', async function () {
      this.timeout(10000);
      groupedByCall([500, 200]);
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => (element as any)._loadError, 'first load fails');
      wsCallback?.({ type: 'audit_event', action: 'tool_call' });
      await waitUntil(
        () => !(element as any)._loadError,
        'live refresh should bring the list back',
        { timeout: 4000 }
      );
      await element.updateComplete;
      expect(rowIds(element)).to.deep.equal(['answer-2']);
      expect(element.shadowRoot?.querySelector('sl-alert[variant="danger"]')).to
        .not.exist;
      element.remove();
    });

    it('keeps the rows and raises no error when a live refresh fails', async function () {
      this.timeout(10000);
      const calls = groupedByCall([200, 500]);
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => !(element as any)._loading, 'first load');
      wsCallback?.({ type: 'audit_event', action: 'tool_call' });
      await waitUntil(
        () =>
          calls() >= 2 &&
          (element as any)._refreshTimer === null &&
          !(element as any)._liveRefreshInFlight,
        'live refresh settles',
        { timeout: 4000 }
      );
      await element.updateComplete;
      expect(rowIds(element)).to.deep.equal(['answer-1']);
      expect((element as any)._loadError).to.equal(null);
      expect(spinnerShown(element)).to.equal(false);
      element.remove();
    });

    it('does not starve the refresh when events arrive faster than the debounce', async function () {
      this.timeout(10000);
      const stats = slowGrouped(50);
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => !(element as any)._loading, 'first load');
      const before = stats.started;
      // Check while the stream is still going, not after it stops.
      for (let i = 0; i < 15; i += 1) {
        wsCallback?.({ type: 'audit_event', action: 'model_gateway_request' });
        await sleep(200);
      }
      expect(
        stats.started,
        'a steady stream still refreshes'
      ).to.be.greaterThan(before);
      element.remove();
    });

    it('drops a live answer for filters the reader has already left', async function () {
      this.timeout(10000);
      // The stale unfiltered answer must land AFTER the filtered one.
      // Equal delays finish in start order, so the filtered row would win
      // even without the generation guard.
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/audit-logs/grouped?')) {
          const filtered = url.includes('tool_name=');
          await sleep(filtered ? 40 : 900);
          return new Response(
            JSON.stringify(groupsFor(filtered ? 'filtered' : 'unfiltered')),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }
        return new Response('[]', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => !(element as any)._loading, 'first load', {
        timeout: 3000,
      });

      wsCallback?.({ type: 'audit_event', action: 'tool_call' });
      // Wait for the live refresh to start, then change the filter.
      await waitUntil(
        () => (element as any)._liveRefreshInFlight,
        'live start',
        {
          timeout: 3000,
        }
      );
      (element as any)._toolNameFilter = 'deploy';
      (element as any)._page = 0;
      void (element as any)._loadTimeline();

      await waitUntil(
        () =>
          !(element as any)._loading && !(element as any)._liveRefreshInFlight,
        'both settle',
        { timeout: 3000 }
      );
      await sleep(1100);
      expect(rowIds(element)).to.deep.equal(['filtered']);
      element.remove();
    });
  });

  it('marks a row sealed only when the payload already carries chain_seq', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.startsWith('/api/v1/audit-logs/grouped?')) {
        return new Response(
          JSON.stringify({
            groups: [
              {
                correlation_id: null,
                outcome: 'created',
                primary_event: {
                  id: 'sealed-1',
                  action: 'runtime_session_created',
                  status: 'created',
                  timestamp: '2026-03-10T10:00:00Z',
                  details: {},
                  chain_seq: 12,
                },
                sub_events: [],
              },
              {
                correlation_id: null,
                outcome: 'created',
                primary_event: {
                  id: 'open-1',
                  action: 'runtime_session_created',
                  status: 'created',
                  timestamp: '2026-03-10T10:01:00Z',
                  details: {},
                  chain_seq: null,
                },
                sub_events: [],
              },
              {
                correlation_id: null,
                outcome: 'created',
                primary_event: {
                  id: 'plain-1',
                  action: 'runtime_session_created',
                  status: 'created',
                  timestamp: '2026-03-10T10:02:00Z',
                  details: {},
                },
                sub_events: [],
              },
            ],
            total: 3,
            skip: 0,
            limit: 50,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response(JSON.stringify({ detail: 'no' }), {
        status: 500,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    await element.updateComplete;
    const marks = [
      ...(element.shadowRoot?.querySelectorAll('[data-testid="seal-mark"]') ??
        []),
    ].map((node) => node.textContent?.trim());
    expect(marks).to.deep.equal(['Sealed 12', 'Unsealed']);
    element.remove();
  });
  it('mounts the chain status chip only after the timeline answers', async () => {
    let releaseGrouped: (() => void) | null = null;
    const gate = new Promise<void>((resolve) => {
      releaseGrouped = resolve;
    });
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.startsWith('/api/v1/audit-logs/grouped?')) {
        await gate;
        return new Response(
          JSON.stringify({ groups: [], total: 0, skip: 0, limit: 50 }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    await waitUntil(
      () => (element as any)._loading,
      'Audit view did not start loading'
    );
    await element.updateComplete;
    expect(element.shadowRoot?.querySelector('audit-integrity-strip')).to.equal(
      null
    );
    releaseGrouped!();
    await waitUntil(
      () => element.shadowRoot?.querySelector('audit-integrity-strip'),
      'chain chip did not mount after the timeline'
    );
    element.remove();
  });

  it('shows upstream error code and reason in the expanded story', async () => {
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    await waitUntil(() => !(element as any)._loading);
    (element as any)._groups = [
      {
        correlation_id: null,
        outcome: 'upstream_error',
        primary_event: {
          id: 'upstream-failure',
          account_id: 'account-1',
          user_id: 'user-1',
          action: 'tool_call',
          resource_type: 'tool',
          resource_id: 'read_record',
          status: 'upstream_error',
          timestamp: '2026-03-10T10:00:00Z',
          details: {
            tool_name: 'read_record',
            error_code: 'insufficient_scope',
            error_reason: 'scope not granted',
          },
        },
        sub_events: [
          {
            id: 'policy-check',
            action: 'policy_allow',
            status: 'allow',
            timestamp: '2026-03-10T10:00:00Z',
            details: { rule_description: 'Read policy' },
          },
        ],
      },
    ];
    await element.updateComplete;
    (element.shadowRoot!.querySelector('.primary-row') as HTMLElement).click();
    await element.updateComplete;
    const story =
      element.shadowRoot!.querySelector('.story-summary')!.textContent!;
    expect(story.replace(/\s+/g, ' ')).to.contain(
      'The upstream server returned an error (insufficient_scope): scope not granted.'
    );
    element.remove();
  });

  it('ends direct and approved call failures with one punctuation mark', () => {
    const view = document.createElement('audit-view') as any;
    const container = document.createElement('div');
    for (const outcome of ['failed', 'upstream_error', 'declined']) {
      for (const error of ['Try again. ', 'Try again', 'Try again!']) {
        for (const approved of [false, true]) {
          if (approved && outcome === 'declined') continue;
          render(
            view._renderStorySummary({
              outcome,
              primary_event: { details: { error_reason: error } },
              sub_events: [
                approved
                  ? {
                      action: 'approval_tool_executed',
                      status: outcome,
                      details: { error },
                    }
                  : { action: 'policy_allow' },
              ],
            }),
            container
          );
          expect(container.textContent!.trim()).to.match(/Try again[.!]$/);
        }
      }
    }
  });

  describe('capped totals and live dedupe (#1592)', () => {
    const sleep = (ms: number) =>
      new Promise<void>((resolve) => setTimeout(resolve, ms));
    const row = (id: string) => ({
      correlation_id: null,
      outcome: 'created',
      primary_event: {
        id,
        account_id: 'account-1',
        user_id: 'user-1',
        action: 'runtime_session_created',
        resource_type: 'runtime_session',
        resource_id: id,
        status: 'created',
        ip_address: null,
        user_agent: null,
        timestamp: '2026-03-10T10:00:00Z',
        details: {},
      },
      sub_events: [],
    });
    const json = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    /** A grouped endpoint with a fixed answer and an optional delay. */
    const grouped = (body: unknown, latencyMs = 0) => {
      const urls: string[] = [];
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/audit-logs/grouped?')) {
          urls.push(url);
          if (latencyMs) await sleep(latencyMs);
          return json(body);
        }
        return json([]);
      });
      return urls;
    };

    it('asks for a capped total and shows it as a lower bound', async () => {
      const groups = Array.from({ length: 25 }, (_, i) => row(`row-${i}`));
      const urls = grouped({
        groups,
        total: 10000,
        skip: 0,
        limit: 25,
        total_capped: true,
      });
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => (element as any)._groups.length === 25);
      await element.updateComplete;

      expect(
        new URL(urls[0], location.origin).searchParams.get('count_limit')
      ).to.equal('10000');
      const meta = element.shadowRoot!.querySelector('.header-meta')!;
      expect(meta.textContent!.replace(/\s+/g, ' ')).to.contain('10K+ events');
      const pager = element.shadowRoot!.querySelector(
        'table-pagination'
      ) as any;
      expect(pager.total).to.equal(null);
      expect(pager.hasNext).to.equal(true);

      // Past the counted pages the next page is still reachable.
      const url = location.href;
      try {
        (element as any)._page = 199;
        (element as any)._goToPage(200);
        expect((element as any)._page).to.equal(200);
      } finally {
        history.replaceState(history.state, '', url);
        element.remove();
      }
    });

    it('does not refetch for an event already on screen', async () => {
      const urls = grouped({ groups: [row('row-1')], total: 1 });
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => (element as any)._groups.length === 1);
      wsCallback?.({ type: 'audit_event', payload: { audit_log_id: 'row-1' } });
      await sleep(900);
      expect(urls).to.have.length(1);
      element.remove();
    });

    it('skips the trailing refresh when the answer already has the row', async () => {
      const urls = grouped({ groups: [row('row-1')], total: 1 }, 500);
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => (element as any)._loading);
      wsCallback?.({ type: 'audit_event', payload: { audit_log_id: 'row-1' } });
      await waitUntil(() => !(element as any)._loading);
      await sleep(900);
      expect(urls).to.have.length(1);
      element.remove();
    });

    it('matches a gateway event to its audit row by usage id', async () => {
      const gatewayRow = {
        ...row('row-gw'),
        primary_event: {
          ...row('row-gw').primary_event,
          action: 'model_gateway_request',
          details: { api_usage_id: 'usage-7' },
        },
      };
      const urls = grouped({ groups: [gatewayRow], total: 1 }, 500);
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => (element as any)._loading);
      // What the gateway emits next to the audit writer's own event.
      wsCallback?.({
        type: 'audit_event',
        payload: { action: 'model_gateway_request', api_usage_id: 'usage-7' },
      });
      wsCallback?.({
        type: 'audit_event',
        payload: { audit_log_id: 'row-gw' },
      });
      await waitUntil(() => !(element as any)._loading);
      await sleep(900);
      expect(urls).to.have.length(1);
      element.remove();
    });

    it('still refreshes for an event that names no row', async function () {
      this.timeout(6000);
      const urls = grouped({ groups: [row('row-1')], total: 1 }, 300);
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => (element as any)._loading);
      wsCallback?.({
        type: 'audit_event',
        payload: { action: 'managed_agent_updated', agent_id: 'a-1' },
      });
      await waitUntil(() => urls.length === 2, 'trailing refresh', {
        timeout: 4000,
      });
      element.remove();
    });

    it('still refreshes for a row the answer does not have', async function () {
      this.timeout(6000);
      const urls = grouped({ groups: [row('row-1')], total: 1 }, 300);
      const element = document.createElement('audit-view') as AuditView;
      document.body.appendChild(element);
      await waitUntil(() => (element as any)._loading);
      wsCallback?.({ type: 'audit_event', payload: { audit_log_id: 'row-2' } });
      await waitUntil(() => urls.length === 2, 'trailing refresh', {
        timeout: 4000,
      });
      element.remove();
    });
  });

  it('narrates an unhonoured require-approval as the allow that took effect', async () => {
    const element = document.createElement('audit-view') as AuditView;
    document.body.appendChild(element);
    await waitUntil(
      () => !(element as any)._loading,
      'Audit view did not finish loading'
    );
    const details = {
      tool_name: 'Bash',
      decision: 'allow',
      rule_description: 'Tool has approval route configured (legacy mode)',
      evaluated_decision: 'require_approval',
      not_applied_reason: 'legacy_tool_approval_not_applied_to_native_checks',
    };
    const primary = {
      id: 'native-allow',
      account_id: 'account-1',
      user_id: 'user-1',
      action: 'policy_allow',
      resource_type: 'policy',
      resource_id: 'Bash',
      status: 'allow',
      ip_address: null,
      user_agent: null,
      timestamp: '2026-03-10T10:00:00Z',
      details,
    };
    (element as any)._groups = [
      {
        correlation_id: 'corr-native',
        outcome: 'allow',
        primary_event: {
          id: 'tool-bash',
          account_id: 'account-1',
          user_id: 'user-1',
          action: 'tool_call',
          resource_type: 'tool',
          resource_id: 'Bash',
          status: 'executed',
          ip_address: null,
          user_agent: null,
          timestamp: '2026-03-10T10:00:00Z',
          details: { tool_name: 'Bash', correlation_id: 'corr-native' },
        },
        sub_events: [
          {
            id: 'native-allow',
            action: 'policy_allow',
            status: 'allow',
            timestamp: primary.timestamp,
            details,
          },
        ],
      },
    ];
    await element.updateComplete;

    expect((element as any)._getPrimaryLabel(primary)).to.equal(
      'Allowed by rule: Bash'
    );
    expect(
      (element as any)._getSubEventLabel({
        id: 'sub',
        action: 'policy_allow',
        status: 'allow',
        timestamp: primary.timestamp,
        details,
      })
    ).to.equal(
      'Rule: Allow — evaluated as approval required; the tool approval route is not applied to native checks'
    );
    expect(
      (element as any)._getSubEventLabel({
        id: 'scoped',
        action: 'policy_allow',
        status: 'allow',
        timestamp: primary.timestamp,
        details: {
          evaluated_decision: 'require_approval',
          not_applied_reason: 'rule_source_not_agent',
        },
      })
    ).to.equal(
      'Rule: Allow — evaluated as approval required; the rule is not for native agent tools'
    );
    expect(
      (element as any)._getSubEventLabel({
        id: 'honoured',
        action: 'policy_require_approval',
        status: 'require_approval',
        timestamp: primary.timestamp,
        details: { rule_description: 'Force-push needs a human' },
      })
    ).to.equal('Rule: require approval — Force-push needs a human');

    (element.shadowRoot!.querySelector('.primary-row') as HTMLElement).click();
    await element.updateComplete;
    const text = (element.shadowRoot!.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain(
      'Rule: Allow — evaluated as approval required; the tool approval route is not applied to native checks'
    );
    expect(text).to.contain(
      'The check allowed the command (evaluated as approval required; the tool approval route is not applied to native checks).'
    );
    expect(text).to.contain('Evaluated decision');
    expect(text).to.contain(
      'The tool approval route is not applied to native checks'
    );
    expect(text).to.not.contain('required approval');

    (element as any)._groups = [
      {
        correlation_id: 'corr-standalone',
        outcome: 'allow',
        primary_event: primary,
        sub_events: [],
      },
    ];
    await element.updateComplete;
    (element.shadowRoot!.querySelector('.primary-row') as HTMLElement).click();
    await element.updateComplete;
    const standalone = (element.shadowRoot!.textContent || '').replace(
      /\s+/g,
      ' '
    );
    expect(standalone).to.contain('Allowed by rule: Bash');
    expect(standalone).to.contain('Evaluated decision');
    expect(standalone).to.not.contain('The check allowed the command');

    element.remove();
  });

  describe('a call in the new list', () => {
    const call = (over: Record<string, unknown> = {}) => ({
      id: 'event-1',
      group: 'call:1',
      timestamp: new Date().toISOString(),
      action: 'tool_call',
      status: 'success',
      actor: 'Example member',
      via_agent: false,
      retention: { state: 'kept' },
      details: {
        tool_name: 'create_refund',
        outcome: 'pending_approval',
        api_key_name: 'Billing bot',
        tool_args: {
          order: 'A-1001',
          amount: 40,
          note: 'Two of three arrived broken',
          reason: 'damaged',
          _preloop_source: 'codex',
        },
      },
      ...over,
    });
    const request = (over: Record<string, unknown>) => ({
      id: 'request-1',
      workflow: 'route-1',
      requested_at: '2026-12-01T10:00:00Z',
      retention: { state: 'kept' },
      ...over,
    });
    const read = async (row: unknown) => {
      const view = document.createElement('audit-view') as any;
      const { annotation, facts } = view.eventRow(row);
      const part = await fixture<HTMLElement>(
        html`<div>
          <p id="under">${annotation}</p>
          <p id="state">${facts[0]}</p>
          <p id="who">${facts[1]}</p>
        </div>`
      );
      return Object.fromEntries(
        [...part.children].map((el) => [
          el.id,
          el.textContent!.replace(/\s+/g, ' ').trim(),
        ])
      );
    };

    it('shows the arguments and the key without opening the row', async () => {
      const shown = await read(call());
      expect(shown.under).to.equal(
        'order: A-1001 · amount: 40 · note: Two of three arrived broken · 1 more'
      );
      expect(shown.state).to.equal('Pending approval');
      expect(shown.who).to.contain('Example member with key Billing bot ·');
    });

    it('says who approved a call and after how long', async () => {
      const shown = await read(
        call({
          decider: 'Example approver',
          approval: request({
            status: 'approved',
            resolved_at: '2026-12-01T10:02:05Z',
          }),
        })
      );
      expect(shown.who).to.contain('Example member with key Billing bot ·');
      expect(shown.who).to.contain('Approved by Example approver after 2m 5s');
    });

    for (const [status, label] of [
      ['expired', 'Not answered'],
      ['declined', 'Denied'],
      ['cancelled', 'Cancelled'],
      ['pending', 'Pending approval'],
    ])
      it(`reads ${label} once the request is ${status}`, async () => {
        const shown = await read(call({ approval: request({ status }) }));
        expect(shown.state).to.equal(label);
      });

    it('leaves out arguments that were kept by name only', async () => {
      const shown = await read(
        call({
          details: {
            tool_name: 'create_refund',
            tool_args: { _preloop_reference: true, fields: ['order'] },
          },
        })
      );
      expect(shown.under).to.equal('');
    });
  });
});
