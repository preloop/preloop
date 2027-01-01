import { setUndoWindowForTest } from '../../approval-hold';
import { aTimeout, html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { setViewport } from '@web/test-runner-commands';

import { Router } from '../../router/router';
import { invalidateApiCaches } from '../../api';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import './approval-view';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import type { ApprovalView } from './approval-view';
import { askedByArgumentRule } from './approval-view';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';

describe('askedByArgumentRule', () => {
  it('is true for a rule that names an argument', () => {
    expect(
      askedByArgumentRule({
        rule_context: { referenced_args: ['stripe_api_operation_id'] },
      })
    ).to.be.true;
    expect(
      askedByArgumentRule({
        rule_context: { expression: 'args.amount > 5000' },
      })
    ).to.be.true;
  });

  it('is false for a rule over the whole tool', () => {
    expect(askedByArgumentRule({ rule_context: { expression: 'true' } })).to.be
      .false;
    expect(askedByArgumentRule({ rule_context: null })).to.be.false;
    expect(askedByArgumentRule({})).to.be.false;
  });
});

describe('ApprovalView', () => {
  let fetchStub: sinon.SinonStub;
  let wsSubscribeStub: sinon.SinonStub;
  let wsStateStub: sinon.SinonStub;
  let governanceWrites: any[] = [];

  function json(data: unknown, status = 200) {
    return new Response(JSON.stringify(data), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  function pendingRequest(overrides: Record<string, unknown> = {}) {
    return {
      id: 'req-1',
      account_id: 'acc-1',
      tool_configuration_id: 'tc-1',
      approval_workflow_id: 'aw-1',
      execution_id: null,
      tool_name: 'shell_command',
      tool_args: { command: 'ls -la' },
      agent_reasoning: 'Listing files to inspect the repo',
      status: 'pending',
      // Relative to now: a pending request whose expiry has passed reads as
      // timed out, so a fixed past date would test the wrong branch.
      requested_at: new Date(Date.now() - 60_000).toISOString(),
      resolved_at: null,
      expires_at: new Date(Date.now() + 60 * 60_000).toISOString(),
      approver_comment: null,
      webhook_posted_at: null,
      webhook_error: null,
      ...overrides,
    };
  }

  it('distinguishes a dedicated upstream key from the incoming caller', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        rule_context: {
          upstream_identity: {
            mode: 'service',
            connection_id: 'example',
            credential_kind: 'key',
          },
        },
      }),
    });
    const el = await fixture<ApprovalView>(
      html`<approval-view requestId="req-1"></approval-view>`
    );
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes(
        'service example · Dedicated API key'
      )
    );
  });

  it('names what was changed on the public page, and sends the version', async () => {
    const posts: Record<string, unknown>[] = [];
    window.history.replaceState({}, '', '?token=link');
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (url.includes('/approval/req-1/data'))
        return json(
          pendingRequest({ arguments_version: 1, changed_arguments: ['to'] })
        );
      if (url.includes('/approval/req-1/decide')) {
        posts.push(JSON.parse(String(init!.body)));
        return json(pendingRequest({ status: 'approved' }));
      }
      return json({ detail: 'no' }, 401);
    });
    try {
      const el = await fixture<ApprovalView>(
        html`<approval-view requestId="req-1"></approval-view>`
      );
      await waitUntil(() =>
        el.shadowRoot!.textContent!.includes('An approver changed to')
      );
      expect(el.shadowRoot!.querySelector('sl-button.edit')).to.equal(null);
      el.shadowRoot!.querySelector<HTMLElement>('sl-button.approve')!.click();
      await waitUntil(() => posts.length);
      expect(posts[0].arguments_version).to.equal(1);
    } finally {
      window.history.replaceState({}, '', location.pathname);
    }
  });

  it('offers Edit in the classic page and approves with changes', async () => {
    const posts: Record<string, unknown>[] = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/edit-form'))
        return json({
          request_id: 'req-1',
          arguments_version: 0,
          arguments: { command: 'ls -la' },
          schema: {
            properties: { command: { type: 'string' } },
            required: ['command'],
          },
        });
      if (init?.method === 'POST') {
        posts.push(JSON.parse(String(init.body)));
        return json(pendingRequest({ status: 'approved' }));
      }
      if (url.endsWith('/approval-requests/req-1'))
        return json(
          pendingRequest({ can_edit_arguments: true, arguments_version: 0 })
        );
      if (url.includes('/auth/users/me'))
        return json({ email: 'jane@example.com', permissions: null });
      return json([]);
    });
    const el = await fixture<ApprovalView>(
      html`<approval-view requestId="req-1"></approval-view>`
    );
    const find = <T extends HTMLElement>(selector: string) =>
      el.shadowRoot!.querySelector<T>(selector);
    await waitUntil(() => find('.decision-bar sl-button.edit'));
    find('sl-button.edit')!.click();
    const field = () =>
      find('argument-editor')?.shadowRoot!.querySelector<HTMLInputElement>(
        '[data-argument="command"]'
      );
    await waitUntil(field);
    field()!.value = 'ls';
    field()!.dispatchEvent(new Event('input'));
    await el.updateComplete;
    expect(find('sl-button.approve')!.textContent).to.contain('with changes');
    find('sl-button.approve')!.click();
    await waitUntil(() => posts.length);
    expect(posts[0]).to.deep.include({
      arguments_version: 0,
      edited_arguments: { command: 'ls' },
    });
  });

  it('leads with the stated intent and treats it as text', async () => {
    const reason = '<img src=x onerror=alert(1)>';
    fetchStub = createFetchStub({
      request: pendingRequest({
        agent_reasoning: reason,
        summary: 'Check files',
      }),
    });
    const el = await fixture<ApprovalView>(
      html`<approval-view requestId="req-1"></approval-view>`
    );
    await waitUntil(() => el.shadowRoot!.textContent!.includes(reason));
    expect(
      el.shadowRoot!.querySelector('.content-section')?.textContent
    ).to.include(reason);
    expect(el.shadowRoot!.querySelector('.content-section img')).to.be.null;
  });

  it('shows SQL statement evidence above the held arguments', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        tool_name: 'execute_sql',
        tool_args: { query: '/* archive */ DELETE FROM sales.orders' },
        rule_context: {
          sql_inspection: {
            language: 'sql',
            argument: 'query',
            statements: [{ kind: 'DELETE', relations: ['sales.orders'] }],
            complete: true,
          },
        },
      }),
    });
    const el = await fixture<ApprovalView>(
      html`<approval-view requestId="req-1"></approval-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('approval-request-content'));
    const evidence = root.querySelector('section.content-section code');
    expect(evidence?.textContent).to.equal('DELETE sales.orders');
    expect(
      evidence!.compareDocumentPosition(
        root.querySelector('approval-request-content')!
      )
    ).to.equal(Node.DOCUMENT_POSITION_FOLLOWING);
    const args = root.querySelector('approval-request-content')!;
    await waitUntil(() => !!args.shadowRoot?.querySelector('approval-code'));
    expect(args.shadowRoot!.querySelector('approval-code')).to.have.property(
      'language',
      'sql'
    );
  });

  it('shows a saved decline and the remaining approver on reload', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        my_decision: 'declined',
        remaining_approver: 'Reviewer B',
      }),
    });
    const el = await fixture<ApprovalView>(
      html`<approval-view requestId="req-1"></approval-view>`
    );
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes(
        'Your denial is recorded. Reviewer B can still approve.'
      )
    );
    expect(el.shadowRoot!.querySelector('.decision-buttons')).not.to.exist;
  });

  it('links an approved member call gated by the account default', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        status: 'approved',
        rule_context: {
          source: 'unknown_tools_default',
          decision: 'require_approval',
          mcp_execution: 'poll',
          upstream_identity: { mode: 'member' },
        },
      }),
    });
    const view = await fixture<ApprovalView>(
      html`<approval-view requestId="req-1"></approval-view>`
    );
    await waitUntil(() => !!view.shadowRoot!.querySelector('sl-card'));
    expect(
      view
        .shadowRoot!.querySelector('a[href*="from_approval"]')
        ?.getAttribute('href')
    ).to.equal(
      '/console/rule-editor?from_approval=req-1&select_arguments=none'
    );
  });

  it('explains when a redacted tool call cannot seed a rule', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        status: 'approved',
        rule_context: {
          source: 'unknown_tools_default',
          tool_args_redacted: true,
        },
      }),
    });
    const view = await fixture<ApprovalView>(
      html`<approval-view requestId="req-1"></approval-view>`
    );
    await waitUntil(() => !!view.shadowRoot!.querySelector('sl-card'));
    expect(view.shadowRoot!.querySelector('[href*="from_approval"]')).not.to
      .exist;
    expect(view.shadowRoot!.textContent).to.include(
      'Call arguments were redacted'
    );
  });

  it('explains why a redacted native call cannot be turned into a rule', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        status: 'expired',
        rule_context: {
          source: 'agent_permission_hook',
          tool_args_redacted: true,
        },
      }),
    });
    const element = await fixture<ApprovalView>(
      html`<approval-view requestId="req-1"></approval-view>`
    );
    await waitUntil(() =>
      element.shadowRoot!.textContent!.includes(
        'The original call arguments are unavailable'
      )
    );
    expect(
      element.shadowRoot!.querySelector('a[href*="from_approval"]')
    ).to.equal(null);
    expect(
      element.shadowRoot!.querySelector('a[href="/console/tools?tab=native"]')
    ).to.exist;
  });

  it('ignores a detached load and reloads when returning to the same approval', async () => {
    fetchStub = createFetchStub();
    let resolveOld!: (response: Response) => void;
    fetchStub.withArgs('/api/v1/approval-requests/req-1').returns(
      new Promise<Response>((resolve) => {
        resolveOld = resolve;
      })
    );
    const element = await fixture<ApprovalView>(
      html`<approval-view requestId="req-1"></approval-view>`
    );
    await waitUntil(() => !!resolveOld);
    element.remove();
    resolveOld(json(pendingRequest({ tool_name: 'detached_tool' })));
    await aTimeout(0);
    expect((element as any).approvalRequest).to.equal(null);
    expect((element as any).tickTimer).to.equal(undefined);

    fetchStub
      .withArgs('/api/v1/approval-requests/req-1')
      .resolves(json(pendingRequest({ tool_name: 'current_tool' })));
    document.body.append(element);
    element.onAfterEnter({ params: { requestId: 'req-1' } });
    await waitUntil(
      () => (element as any).approvalRequest?.tool_name === 'current_tool'
    );
    element.remove();
  });

  for (const id of [
    '..%2F..%2Fusers',
    'req%3Fadmin=true',
    'req%23hash',
    'req%5Cusers',
  ]) {
    it(`rejects an unsafe decoded router request ID: ${id}`, async () => {
      fetchStub = createFetchStub();
      const outlet = await fixture<HTMLElement>(html`<div></div>`);
      const router = new Router(outlet);
      await router.setRoutes(
        [{ path: '/console/approval/:requestId', component: 'approval-view' }],
        true
      );
      await router.render('/console/approval/req-1');
      const element = outlet.querySelector('approval-view') as ApprovalView;
      await waitUntil(() => !(element as any).loading);
      fetchStub.resetHistory();
      await router.render(`/console/approval/${id}`);
      router.unsubscribe();
      await element.updateComplete;
      await aTimeout(20);
      expect(
        fetchStub
          .getCalls()
          .map((call) => String(call.args[0]))
          .filter((url) => !url.startsWith('/assets/'))
      ).to.deep.equal([]);
      expect((element as any).approvalRequest).to.equal(null);
      expect((element as any).loadFailure?.kind).to.equal('not_found');
    });
  }

  for (const id of ['.', '..']) {
    it(`rejects a dot path segment supplied to the view: ${id}`, async () => {
      fetchStub = createFetchStub();
      const element = await fixture<ApprovalView>(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      );
      await waitUntil(() => !(element as any).loading);
      fetchStub.resetHistory();
      element.onAfterEnter({ params: { requestId: id } });
      await element.updateComplete;
      expect(
        fetchStub
          .getCalls()
          .filter((call) => !String(call.args[0]).startsWith('/assets/'))
      ).to.deep.equal([]);
      expect((element as any).approvalRequest).to.equal(null);
    });
  }

  it('loads another approval on the same element after a decision', async () => {
    fetchStub = createFetchStub();
    fetchStub
      .withArgs('/api/v1/approval-requests/req-2')
      .resolves(json(pendingRequest({ id: 'req-2', tool_name: 'next_tool' })));
    const outlet = await fixture<HTMLElement>(html`<div></div>`);
    const router = new Router(outlet);
    await router.setRoutes(
      [{ path: '/console/approval/:requestId', component: 'approval-view' }],
      true
    );
    await router.render('/console/approval/req-1');
    const element = outlet.querySelector('approval-view') as ApprovalView;
    const view = element as any;
    await waitUntil(() => !view.loading);
    await view.submitDecision('approve', {}, 'Approved');
    expect(view.decisionTaken).to.equal(true);
    view.comment = 'old comment';
    view.alwaysAllow = true;
    view.publicOnly = true;
    view.loadFailure = { kind: 'error', message: 'old error' };
    await router.render('/console/approval/req-2');
    expect(outlet.querySelector('approval-view')).to.equal(element);
    router.unsubscribe();
    await waitUntil(
      () => view.approvalRequest?.id === 'req-2' && !view.loading
    );
    await element.updateComplete;
    expect(view.decisionTaken).to.equal(false);
    expect(view.comment).to.equal('');
    expect(view.alwaysAllow).to.equal(false);
    expect(view.publicOnly).to.equal(false);
    expect(view.loadFailure).to.equal(null);
    expect(view.submitting).to.equal(false);
    expect(view.waitingNext).to.deep.equal([]);
    expect(view.waitingNextFetched).to.equal(0);
    expect(element.shadowRoot!.textContent).to.contain('next_tool');
    expect(
      element.shadowRoot!.querySelectorAll('.decision-bar sl-button').length
    ).to.equal(2);
    await view.submitDecision('approve', {}, 'Approved');
    expect(
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).endsWith('/req-2/approve'))
    ).to.equal(true);
  });

  it('ignores a previous request response after navigation', async () => {
    fetchStub = createFetchStub();
    let resolveOld!: (response: Response) => void;
    fetchStub.withArgs('/api/v1/approval-requests/req-1').returns(
      new Promise<Response>((resolve) => {
        resolveOld = resolve;
      })
    );
    fetchStub
      .withArgs('/api/v1/approval-requests/req-2')
      .resolves(json(pendingRequest({ id: 'req-2' })));
    const element = await fixture<ApprovalView>(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    );
    const view = element as any;
    element.onAfterEnter({ params: { requestId: 'req-2' } });
    await waitUntil(
      () => view.approvalRequest?.id === 'req-2' && !view.loading
    );
    resolveOld(json(pendingRequest()));
    await aTimeout(20);
    expect(view.approvalRequest.id).to.equal('req-2');
    expect(view.loading).to.equal(false);
  });

  for (const resource of ['decision', 'history', 'queue']) {
    it(`ignores a delayed ${resource} response from the previous route`, async () => {
      fetchStub = createFetchStub();
      fetchStub
        .withArgs('/api/v1/approval-requests/req-2')
        .resolves(json(pendingRequest({ id: 'req-2' })));
      const element = await fixture<ApprovalView>(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      );
      const view = element as any;
      await waitUntil(() => !view.loading);
      let finish!: (response: Response) => void;
      const endpoint =
        resource === 'decision'
          ? '/api/v1/approval-requests/req-1/approve'
          : resource === 'history'
            ? '/api/v1/approval-requests/req-1/history'
            : '/api/v1/approval-requests?status=pending&limit=100';
      fetchStub.withArgs(endpoint).returns(
        new Promise<Response>((resolve) => {
          finish = resolve;
        })
      );
      const pending =
        resource === 'decision'
          ? view.submitDecision('approve', {}, 'Approved')
          : resource === 'history'
            ? view.loadHistory()
            : view.loadWaitingNext();
      element.onAfterEnter({ params: { requestId: 'req-2' } });
      await waitUntil(
        () => view.approvalRequest?.id === 'req-2' && !view.loading
      );
      const history = view.history;
      finish(
        json(
          resource === 'decision'
            ? pendingRequest({ status: 'approved' })
            : [{ id: 'stale' }]
        )
      );
      await pending;
      expect(view.approvalRequest.id).to.equal('req-2');
      expect(view.approvalRequest.status).to.equal('pending');
      expect(view.history).to.equal(history);
      expect(view.decisionTaken).to.equal(false);
      expect(view.submitting).to.equal(false);
      expect(view.waitingNext).to.deep.equal([]);
    });
  }

  function questionRequest(overrides: Record<string, unknown> = {}) {
    return pendingRequest({
      tool_name: 'ask_user',
      tool_args: { question: 'Which colour?' },
      summary: 'Which colour?',
      is_question: true,
      question: 'Which colour?',
      question_options: ['blue', 'green'],
      allow_free_text: true,
      ...overrides,
    });
  }

  /** The waiver form preset 006 asks for: pick rows, give a reason each. */
  const WAIVER_SCHEMA = {
    type: 'object',
    properties: {
      waived: {
        type: 'array',
        title: 'Findings to waive',
        items: {
          type: 'object',
          properties: {
            id: { type: 'string', enum: ['CVE-1', 'CVE-2'] },
            reason: { type: 'string', title: 'Reason', minLength: 5 },
          },
          required: ['id', 'reason'],
        },
      },
      approver: { type: 'string', title: 'Approver', 'x-autofill': 'author' },
    },
    required: ['waived'],
  } as any;

  function createFetchStub(
    opts: {
      request?: Record<string, unknown> | null;
      getFails?: boolean;
      getStatus?: number;
      getThrows?: boolean;
      history?: Array<Record<string, unknown>> | null;
      publicData?: Record<string, unknown> | null;
      decideHistory?: Array<Record<string, unknown>>;
      pendingQueue?: Record<string, unknown>[];
      permissions?: string[] | null;
      governance?: Record<string, unknown>;
      heldContent?: Record<string, unknown>;
    } = {}
  ) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        if (
          /\/api\/v1\/approval-requests\/req-1$/.test(url) &&
          method === 'GET'
        ) {
          if (opts.getThrows) {
            throw new TypeError('Failed to fetch');
          }
          if (opts.getStatus) {
            return json({ detail: 'boom' }, opts.getStatus);
          }
          if (opts.getFails) {
            return json({ detail: 'boom' }, 500);
          }
          if (opts.request === null) {
            return json(null);
          }
          return json(opts.request ?? pendingRequest());
        }

        if (url.endsWith('/req-1/original-args')) {
          return opts.heldContent
            ? json({ request_id: 'req-1', tool_args: opts.heldContent })
            : json({ detail: 'No original content' }, 404);
        }

        if (/\/history$/.test(url) && method === 'GET') {
          if (opts.history === null) {
            return json({ detail: 'none' }, 404);
          }
          return json(
            opts.history ?? [
              {
                id: 'ev-1',
                event_type: 'approval_requested',
                detail: "Approval requested for tool 'shell_command'",
                comment: null,
                actor_id: null,
                actor_email: null,
                timestamp: '2026-06-01T10:00:00Z',
              },
              {
                id: 'ev-2',
                event_type: 'notification_sent',
                detail: 'Notification via email to jane@example.com (sent)',
                comment: null,
                actor_id: null,
                actor_email: null,
                timestamp: '2026-06-01T10:00:01Z',
              },
            ]
          );
        }

        if (
          /\/api\/v1\/approval-requests\?status=pending/.test(url) &&
          method === 'GET'
        ) {
          return json(
            opts.pendingQueue ?? [
              pendingRequest(),
              pendingRequest({
                id: 'req-2',
                expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
              }),
            ]
          );
        }

        if (url === '/api/v1/auth/users/me') {
          return json({
            id: 'user-1',
            username: 'tester',
            email: 'tester@example.com',
            permissions: opts.permissions ?? null,
          });
        }

        if (/\/api\/v1\/agents\/[^/]+\/governance$/.test(url)) {
          if (method === 'PUT') {
            governanceWrites.push(JSON.parse(String(init!.body)));
            return json({
              subject_type: 'managed_agents',
              subject_id: 'agent-1',
              config: governanceWrites[governanceWrites.length - 1],
            });
          }
          return json({
            subject_type: 'managed_agents',
            subject_id: 'agent-1',
            config: opts.governance ?? {
              allowed_models: [],
              model_budgets: {},
              tool_rules: {},
            },
          });
        }

        if (/\/approval\/req-1\/data/.test(url) && method === 'GET') {
          if (opts.publicData === null) {
            return json({ detail: 'invalid token' }, 404);
          }
          return json(
            opts.publicData ?? {
              id: 'req-1',
              tool_name: 'shell_command',
              tool_args: { command: 'ls -la' },
              agent_reasoning: null,
              status: 'pending',
              requested_at: '2026-06-01T10:00:00Z',
              expires_at: '2026-06-01T11:00:00Z',
              resolved_at: null,
              history: [],
            }
          );
        }

        if (/\/approval\/req-1\/decide/.test(url) && method === 'POST') {
          return json({
            id: 'req-1',
            tool_name: 'shell_command',
            tool_args: { command: 'ls -la' },
            rule_draft_eligible: opts.publicData?.rule_draft_eligible,
            agent_reasoning: null,
            status: 'approved',
            requested_at: '2026-06-01T10:00:00Z',
            expires_at: '2026-06-01T11:00:00Z',
            resolved_at: '2026-06-01T10:30:00Z',
            history: opts.decideHistory ?? [],
          });
        }

        if (/\/runners\/[^/]+\/flow-grants$/.test(url) && method === 'POST') {
          return json({
            id: 'grant-1',
            runner_id: 'runner-1',
            flow_id: 'flow-1',
            flow_name: 'Nightly review',
            created_at: '2026-06-01T10:30:00Z',
          });
        }

        if (url.includes('/approve') && method === 'POST') {
          return json(
            pendingRequest({
              status: 'approved',
              resolved_at: '2026-06-01T10:30:00Z',
            })
          );
        }

        if (url.includes('/decline') && method === 'POST') {
          return json(
            pendingRequest({
              status: 'declined',
              resolved_at: '2026-06-01T10:30:00Z',
            })
          );
        }

        return json({ detail: `Unhandled: ${method} ${url}` }, 500);
      });
  }

  beforeEach(() => {
    setUndoWindowForTest(0);
    invalidateApiCaches();
    governanceWrites = [];
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    wsSubscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .returns(() => {});
    wsStateStub = sinon
      .stub(unifiedWebSocketManager, 'onStateChange')
      .returns(() => {});
  });

  afterEach(async () => {
    invalidateApiCaches();
    fetchStub?.restore();
    wsSubscribeStub.restore();
    wsStateStub.restore();
    resetConfirmDialogForTests();
    // Let toast() attach its show callback, then let Shoelace remove the
    // alerts itself. Removing them directly leaves delayed hide callbacks.
    await new Promise<void>((resolve) =>
      requestAnimationFrame(() => resolve())
    );
    await Promise.all(
      Array.from(document.querySelectorAll('sl-alert')).map((alert) =>
        alert.hide()
      )
    );
    localStorage.clear();
  });

  async function renderRequest(request: Record<string, unknown>) {
    fetchStub = createFetchStub({ request });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;
    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;
    return element;
  }

  for (const modern of [true, false]) {
    it(`updates the MCP wake plan and receipt (new console: ${modern})`, async () => {
      setNewConsoleForTest(modern);
      try {
        const request = pendingRequest({
          rule_context: { mcp_execution: 'inline' },
        });
        const view = await renderRequest(request);
        const reason =
          'Preloop prompts the idle session to collect the decision.';
        const update = (type: string, status: string) =>
          (view as any).handleWebSocketMessage({
            type,
            status,
            approval_request_id: request.id,
            rule_context: { mcp_execution: 'poll' },
          });
        Object.assign(request, {
          if_decided: { action: 'prompt', reason, alternatives: [] },
          rule_context: { mcp_execution: 'poll' },
        });
        update('approval_updated', 'pending');
        await waitUntil(() => view.shadowRoot!.textContent!.includes(reason));
        Object.assign(request, {
          status: 'approved',
          if_decided: null,
          continuation: { action: 'prompt', state: 'sent' },
        });
        update('approval_approved', 'approved');
        await waitUntil(() =>
          view.shadowRoot!.textContent!.includes('The session was told')
        );
        expect(view.shadowRoot!.textContent).not.to.contain(reason);
      } finally {
        resetConsolePreferencesForTest();
      }
    });

    it(`shows partial requests before the warning (new console: ${modern})`, async () => {
      setNewConsoleForTest(modern);
      try {
        const view = await renderRequest(
          pendingRequest({
            tool_name: 'execute',
            tool_args: { code: "fetch('/graphql', {method:'POST'}); finish()" },
            rule_context: {
              code_inspection: {
                complete: false,
                requests: [
                  { method: 'POST', path: '/graphql', resolved: true },
                ],
                reason: 'indirect or unknown function call on line 1',
              },
            },
          })
        );
        const root = view.shadowRoot!;
        const label = Array.from(root.querySelectorAll('h2')).find(
          (h) => h.textContent?.trim() === 'Requests'
        );
        const section = label!.parentElement!;
        const text = section.textContent!.replace(/\s+/g, ' ');
        expect(text).to.contain('POST /graphql (counts as a write)');
        expect(text).to.contain(
          'Preloop could not work out every request in this code, so read it before approving.'
        );
        expect(text.indexOf('POST /graphql')).to.be.lessThan(
          text.indexOf('Preloop could not')
        );
        const details = section.querySelector('details')!;
        expect(details.open).to.equal(false);
        expect(details.textContent).to.contain(
          'unknown function call on line 1'
        );
      } finally {
        resetConsolePreferencesForTest();
      }
    });

    it(`shows a failed note change after a vote (new console: ${modern})`, async () => {
      setNewConsoleForTest(modern);
      try {
        const notice = 'The note changed during review. Read it and ask again.';
        const view = await renderRequest(
          pendingRequest({
            status: 'approved',
            tool_name: 'update_connection_note',
            tool_args: {
              current_note: 'Old',
              note: 'New',
              reason: 'Correct it',
            },
            rule_context: { connection_note_review: true },
            execution_notice: notice,
          })
        );
        expect(view.shadowRoot!.textContent).to.contain(notice);
      } finally {
        resetConsolePreferencesForTest();
      }
    });

    it(`shows the complete note change as plain text (new console: ${modern})`, async () => {
      setNewConsoleForTest(modern);
      try {
        const view = await renderRequest(
          pendingRequest({
            tool_name: 'update_connection_note',
            tool_args: {
              current_note: 'Keep this line.\nOld guidance',
              note: 'Keep this line.\n<b>New guidance</b>',
              reason: 'Correct the instructions',
            },
            rule_context: { connection_note_review: true },
          })
        );
        const review = view.shadowRoot!.querySelector('.note-review')!;
        expect(review.textContent).to.contain('even if the agent disconnects');
        expect(review.textContent).to.contain('Correct the instructions');
        expect(review.querySelector('del')!.textContent).to.contain(
          'Old guidance'
        );
        expect(review.querySelector('ins')!.textContent).to.contain(
          '<b>New guidance</b>'
        );
        expect(review.querySelector('b')).to.be.null;
        expect(review.textContent?.match(/Keep this line/g)).to.have.length(2);
      } finally {
        resetConsolePreferencesForTest();
      }
    });
  }

  function decisionCall(action: 'approve' | 'decline') {
    return fetchStub
      .getCalls()
      .find(
        (c) =>
          String(c.args[0]).includes(`/${action}`) &&
          String((c.args[1] as RequestInit)?.method || '').toUpperCase() ===
            'POST'
      );
  }

  it('focuses the comment from a decline link and posts it after confirmation', async () => {
    const originalUrl = location.href;
    history.replaceState(null, '', '?action=decline');
    try {
      const element = await renderRequest(pendingRequest());
      const comment = element.shadowRoot!.querySelector(
        'sl-input.decision-comment'
      )!;
      await waitUntil(
        () => element.shadowRoot!.activeElement === comment,
        'decline link did not focus the comment'
      );
      expect(decisionCall('decline')).to.be.undefined;

      comment.value = 'Please narrow the request';
      comment.dispatchEvent(new Event('sl-input'));
      element.shadowRoot!.querySelector<HTMLElement>('.deny')!.click();
      await waitUntil(
        () => !!document.querySelector('confirm-dialog'),
        'no confirm dialog'
      );
      expect(decisionCall('decline')).to.be.undefined;
      document
        .querySelector('confirm-dialog')!
        .shadowRoot!.querySelector<HTMLElement>(
          '[data-testid="confirm-dialog-confirm"]'
        )!
        .click();

      await waitUntil(() => !!decisionCall('decline'), 'no decline call');
      const [url, options] = decisionCall('decline')!.args;
      expect(String(url)).to.include('/approval-requests/req-1/decline');
      expect(
        JSON.parse((options as RequestInit).body as string).comment
      ).to.equal('Please narrow the request');
    } finally {
      history.replaceState(null, '', originalUrl);
    }
  });

  describe('rejected decisions without a WebSocket update', () => {
    for (const publicOnly of [false, true]) {
      for (const status of ['approved', 'declined', 'expired', 'cancelled']) {
        it(`reconciles ${publicOnly ? 'public' : 'authenticated'} already ${status}`, async () => {
          const element = await renderRequest(
            pendingRequest({ managed_agent_id: 'agent-1' })
          );
          const view = element as any;
          view.publicOnly = publicOnly;
          view.comment = 'Keep my explanation';
          view.alwaysAllow = true;
          const originalUrl = location.href;
          if (publicOnly) history.replaceState({}, '', '?token=example-token');
          try {
            fetchStub
              .withArgs(sinon.match(publicOnly ? /\/decide\?/ : /\/approve$/))
              .resolves(
                json(
                  {
                    detail: `${publicOnly ? 'Approval request' : 'Request'} already ${status}`,
                  },
                  400
                )
              );
            fetchStub
              .withArgs(
                sinon.match(
                  publicOnly ? /\/data\?/ : /\/approval-requests\/req-1$/
                )
              )
              .resolves(
                json(
                  pendingRequest({
                    status,
                    history: [
                      {
                        event_type: status,
                        detail: 'Resolved elsewhere',
                        timestamp: new Date().toISOString(),
                      },
                    ],
                  })
                )
              );
            await view.handleApprove();
            await element.updateComplete;
            expect(view.approvalRequest.status).to.equal(status);
            expect(view.comment).to.equal('Keep my explanation');
            expect(view.submitting).to.equal(false);
            expect(element.shadowRoot!.querySelector('.decision-bar')).not.to
              .exist;
            expect(element.shadowRoot!.textContent).not.to.contain(
              'is paused until you decide'
            );
            expect(governanceWrites).to.have.length(0);
          } finally {
            history.replaceState({}, '', originalUrl);
          }
        });
      }
    }

    it('blocks stale decisions and offers a retry when the refresh fails', async () => {
      const element = await renderRequest(pendingRequest());
      const view = element as any;
      const liveRegion = element.shadowRoot!.querySelector(
        '[data-console-status]'
      )!;
      view.comment = 'Keep my explanation';
      fetchStub
        .withArgs('/api/v1/approval-requests/req-1/approve')
        .resolves(json({ detail: 'Request already approved' }, 400));
      fetchStub
        .withArgs('/api/v1/approval-requests/req-1')
        .resolves(json({}, 503));
      await view.handleApprove();
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('.decision-bar')).not.to.exist;
      expect(
        element.shadowRoot!.querySelector('.status-badge')!.textContent
      ).to.contain('Status unavailable');
      expect(
        element.shadowRoot!.querySelector('.decision-recovery')!.textContent
      ).to.contain('Retry');
      expect(
        element.shadowRoot!.querySelector('[data-console-status]')
      ).to.equal(liveRegion);
      expect(liveRegion.textContent).to.contain('Use Retry status');
      expect(
        element
          .shadowRoot!.querySelector('.decision-recovery')!
          .hasAttribute('role')
      ).to.equal(false);
      fetchStub.resetHistory();
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' }));
      await aTimeout(0);
      expect(decisionCall('approve')).to.equal(undefined);
      fetchStub
        .withArgs('/api/v1/approval-requests/req-1')
        .resolves(json(pendingRequest()));
      const retry = element.shadowRoot!.querySelector(
        '.retry-status'
      ) as HTMLElement;
      retry.focus();
      retry.click();
      await waitUntil(() => !view.reconciliationRequired);
      await element.updateComplete;
      expect(
        (element.shadowRoot!.querySelector('.decision-comment') as any).value
      ).to.equal('Keep my explanation');
      expect(view.submitting).to.equal(false);
      expect(element.shadowRoot!.activeElement).to.equal(
        element.shadowRoot!.querySelector('.status-badge')
      );
      expect(liveRegion.textContent).to.contain('Request status: Pending');
    });

    it('ignores a reconciliation result after navigating to another request', async () => {
      const element = await renderRequest(pendingRequest());
      const view = element as any;
      let complete!: (response: Response) => void;
      fetchStub
        .withArgs('/api/v1/approval-requests/req-1/approve')
        .resolves(json({ detail: 'Request already approved' }, 400));
      fetchStub.withArgs('/api/v1/approval-requests/req-1').returns(
        new Promise<Response>((resolve) => {
          complete = resolve;
        })
      );
      const decision = view.handleApprove();
      await waitUntil(() => view.reconciling);
      fetchStub
        .withArgs('/api/v1/approval-requests/req-2')
        .resolves(json(pendingRequest({ id: 'req-2' })));
      element.requestId = 'req-2';
      await element.updateComplete;
      await waitUntil(() => view.approvalRequest?.id === 'req-2');
      complete(json(pendingRequest({ status: 'approved' })));
      await decision;
      expect(view.approvalRequest.id).to.equal('req-2');
      expect(view.approvalRequest.status).to.equal('pending');
      expect(view.reconciliationRequired).to.equal(false);
    });

    for (const failure of ['network', 'server', 'validation']) {
      it(`keeps form input and allows retry after a ${failure} failure`, async () => {
        const element = await renderRequest(
          pendingRequest({
            question_schema: {
              type: 'object',
              properties: { reason: { type: 'string', title: 'Reason' } },
            },
          })
        );
        const view = element as any;
        const form = element.shadowRoot!.querySelector('answer-form') as any;
        await form.updateComplete;
        const input = form.shadowRoot.querySelector('.field-input');
        input.value = 'My explanation';
        input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
        await form.updateComplete;
        view.comment = 'Keep comment';
        const post = fetchStub.withArgs(
          '/api/v1/approval-requests/req-1/approve'
        );
        if (failure === 'network')
          post.rejects(new TypeError('Failed to fetch'));
        else
          post.resolves(
            json(
              {
                detail:
                  failure === 'validation'
                    ? {
                        message: 'Answer invalid',
                        errors: [
                          { path: 'reason', message: 'Please explain more' },
                        ],
                      }
                    : 'Unavailable',
              },
              failure === 'validation' ? 422 : 503
            )
          );
        fetchStub.resetHistory();
        await view.submitDecision(
          'approve',
          { answer: { reason: 'My explanation' }, comment: view.comment },
          'Approved'
        );
        await element.updateComplete;
        await form.updateComplete;
        expect(element.shadowRoot!.querySelector('answer-form')).to.equal(form);
        expect(form.shadowRoot.querySelector('.field-input').value).to.equal(
          'My explanation'
        );
        if (failure === 'validation')
          expect(form.shadowRoot.textContent).to.contain('Please explain more');
        expect(view.comment).to.equal('Keep comment');
        expect(view.submitting).to.equal(false);
        expect(view.reconciliationRequired).to.equal(false);
        expect(
          fetchStub
            .getCalls()
            .filter(
              (call) =>
                String(call.args[0]) === '/api/v1/approval-requests/req-1'
            )
        ).to.have.length(0);
      });
    }
  });

  describe('an expired pending request', () => {
    it('renders as not answered with no decision bar', async () => {
      const element = await renderRequest(
        pendingRequest({
          requested_at: '2026-07-13T14:59:10Z',
          expires_at: '2026-07-13T15:04:10Z',
        })
      );

      expect(element.shadowRoot?.textContent).to.contain('Not answered');
      expect(element.shadowRoot?.textContent).to.not.contain('Pending');
      expect(element.shadowRoot?.querySelector('.decision-bar')).to.not.exist;
    });

    it('ignores the decision keys', async () => {
      await renderRequest(
        pendingRequest({
          requested_at: '2026-07-13T14:59:10Z',
          expires_at: '2026-07-13T15:04:10Z',
        })
      );

      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' }));
      await aTimeout(0);
      expect(decisionCall('approve'), 'a key decided an expired request').to.be
        .undefined;
    });
  });

  describe('the decision bar', () => {
    for (const action of ['approve', 'decline'] as const) {
      it(`explains a requester credential rejection beside the buttons on ${action}`, async () => {
        const element = await renderRequest(pendingRequest());
        fetchStub
          .withArgs(`/api/v1/approval-requests/req-1/${action}`)
          .resolves(
            json(
              {
                detail: {
                  code: 'requester_credential',
                  message:
                    'Use a different credential to decide this approval request.',
                },
              },
              403
            )
          );
        await (element as any).submitDecision(action, {}, '');
        await element.updateComplete;

        const bar = element.shadowRoot!.querySelector('.decision-bar')!;
        expect(bar.querySelector('.decision-buttons')).to.exist;
        const message = bar.querySelector('[role="alert"]')?.textContent;
        expect(message?.replace(/\s+/g, ' ').trim()).to.equal(
          'This request was raised from your own session. Someone else, or you from another sign-in, has to decide it.'
        );
      });
    }

    it('states what is paused and counts down to the expiry', async () => {
      const element = await renderRequest(pendingRequest());

      const bar = element.shadowRoot?.querySelector('.decision-bar');
      expect(bar, 'expected a sticky decision bar').to.exist;
      expect(bar?.textContent).to.contain('is paused until you decide');
      expect(bar?.textContent).to.contain('expires in');
      expect(bar?.querySelector('.row-approve, .approve')).to.exist;
      const deny = bar?.querySelector('.deny') as HTMLElement;
      expect(deny.getAttribute('variant')).to.equal('danger');
      expect(deny.hasAttribute('outline'), 'Deny must be outline').to.be.true;
    });

    it('shows no countdown once the agent stopped waiting (#2818)', async () => {
      const base = pendingRequest();
      const element = await renderRequest({
        ...base,
        execution_notice:
          'The agent stopped waiting, so this call will not run.',
        rule_context: {
          ...(base.rule_context || {}),
          source: 'tool_default_workflow',
          decision: 'require_approval',
          rule_name: 'Example rule',
          caller_stopped_at: new Date().toISOString(),
        },
      } as any);
      const text = element.shadowRoot!.textContent || '';
      expect(text).to.contain('this call will not run');
      expect(text).not.to.contain('expires in');
    });

    it('names the comment field and hides the shortcut from screen readers', async () => {
      const element = await renderRequest(pendingRequest());
      const bar = element.shadowRoot?.querySelector(
        '.decision-bar'
      ) as HTMLElement;

      // Shoelace wires the label to the inner input, so a label attribute is
      // what gives the field an accessible name; a placeholder alone does not.
      const comment = bar.querySelector('.decision-comment') as HTMLElement;
      expect(
        comment.getAttribute('label'),
        'the comment field needs an accessible name'
      ).to.contain('Comment');
    });

    it('ignores decision letters without a deliberate choice', async () => {
      await renderRequest(pendingRequest());
      for (const key of ['a', 'd', 'A', 'D'])
        document.dispatchEvent(new KeyboardEvent('keydown', { key }));
      await aTimeout(0);
      expect(decisionCall('approve')).to.equal(undefined);
      expect(decisionCall('decline')).to.equal(undefined);
      expect(document.querySelector('confirm-dialog')).to.equal(null);
    });

    it('keeps a held public keyboard approval bound to the original link on pagehide', async () => {
      setUndoWindowForTest(5000);
      const element = await renderRequest(pendingRequest());
      const view = element as any;
      view.publicOnly = true;
      const previous = location.href;
      try {
        history.replaceState({}, '', '?token=first');
        const pending = view.handleApprove(true);
        await waitUntil(() => element.shadowRoot!.querySelector('[data-undo]'));
        history.replaceState({}, '', '?token=second');
        view.requestId = 'req-2';
        window.dispatchEvent(new Event('pagehide'));
        await pending;
        const call = fetchStub
          .getCalls()
          .find((c) => String(c.args[0]).includes('/decide?'));
        expect(String(call?.args[0])).to.include(
          '/approval/req-1/decide?token=first'
        );
        expect((call?.args[1] as RequestInit).keepalive).to.equal(true);
      } finally {
        history.replaceState({}, '', previous);
      }
    });

    it('sends an approval only after Undo was offered', async () => {
      setUndoWindowForTest(150);
      const element = await renderRequest(pendingRequest());
      const root = element.shadowRoot!;
      const approve = () => root.querySelector<HTMLElement>('.approve');
      approve()!.click();
      await waitUntil(() => root.querySelector('[data-undo]'));
      expect(root.textContent).to.contain('Nothing has run yet');
      expect(approve()).to.equal(null);
      root.querySelector<HTMLElement>('[data-undo]')!.click();
      await waitUntil(approve);
      await aTimeout(200);
      expect(decisionCall('approve'), 'sent after Undo').to.equal(undefined);
      approve()!.click();
      await waitUntil(() => !!decisionCall('approve'));
    });

    it('keeps Undo with its own request when another one opens', async () => {
      setUndoWindowForTest(400);
      const element = await renderRequest(pendingRequest());
      const root = element.shadowRoot!;
      fetchStub
        .withArgs('/api/v1/approval-requests/req-2')
        .resolves(json(pendingRequest({ id: 'req-2' })));
      const show = async (id: string) => {
        element.requestId = id;
        await element.updateComplete;
        await waitUntil(() => !(element as any).loading);
        await element.updateComplete;
      };
      root.querySelector<HTMLElement>('.approve')!.click();
      await waitUntil(() => root.querySelector('[data-undo]'));

      await show('req-2');
      expect(root.querySelector('[data-undo]'), 'on the other').to.equal(null);
      expect(root.querySelector('.approve')).to.not.equal(null);

      await show('req-1');
      expect(root.querySelector('[data-undo]'), 'back again').to.not.equal(
        null
      );
      expect(root.querySelector('.approve')).to.equal(null);
      const reads = () =>
        fetchStub
          .getCalls()
          .filter((c) => /approval-requests\/req-1$/.test(String(c.args[0])))
          .length;
      const before = reads();
      await waitUntil(() => !!decisionCall('approve'));
      await waitUntil(() => reads() > before, 'the outcome was not read');
      await waitUntil(() => !root.querySelector('[data-undo]'));
    });

    it('takes it back after the person left and returned', async () => {
      setUndoWindowForTest(400);
      const element = await renderRequest(pendingRequest());
      const root = element.shadowRoot!;
      root.querySelector<HTMLElement>('.approve')!.click();
      await waitUntil(() => root.querySelector('[data-undo]'));
      fetchStub
        .withArgs('/api/v1/approval-requests/req-2')
        .resolves(json(pendingRequest({ id: 'req-2' })));
      for (const id of ['req-2', 'req-1']) {
        element.requestId = id;
        await element.updateComplete;
        await waitUntil(() => !(element as any).loading);
      }
      await waitUntil(() => root.querySelector('[data-undo]'));
      root.querySelector<HTMLElement>('[data-undo]')!.click();
      await waitUntil(() => root.querySelector('.approve'));
      await aTimeout(450);
      expect(decisionCall('approve')).to.equal(undefined);
    });

    it('still sends it when the person opens another page', async () => {
      setUndoWindowForTest(100);
      const element = await renderRequest(pendingRequest());
      element.shadowRoot!.querySelector<HTMLElement>('.approve')!.click();
      await waitUntil(() => element.shadowRoot!.querySelector('[data-undo]'));
      element.remove();
      await waitUntil(() => !!decisionCall('approve'));
    });

    it('does not toast twice when the websocket echoes this page own decision', async () => {
      const element = await renderRequest(pendingRequest());

      await (element as any).handleApprove();
      await element.updateComplete;
      const afterDecision = document.querySelectorAll('sl-alert').length;

      (element as any).handleWebSocketMessage({
        type: 'approval_approved',
        approval_request_id: 'req-1',
        status: 'approved',
        resolved_at: new Date().toISOString(),
      });
      await element.updateComplete;

      expect(
        document.querySelectorAll('sl-alert').length,
        'the echoed websocket update toasted the same decision again'
      ).to.equal(afterDecision);
    });

    it('points at the next waiting request once a decision is taken', async () => {
      const element = await renderRequest(pendingRequest());

      await (element as any).handleApprove();
      await element.updateComplete;

      const line = element.shadowRoot?.querySelector('.post-decision');
      expect(line, 'expected the post-decision line').to.exist;
      expect(line?.textContent).to.contain('Back to approvals');
      expect(line?.textContent).to.contain('Next waiting (1)');
      const next = line?.querySelector('a[href*="/console/approval/"]');
      expect(next?.getAttribute('href')).to.equal('/console/approval/req-2');
    });

    it('says 100+ when the pending page is full, not a count that looks total', async () => {
      const pendingQueue = Array.from({ length: 100 }, (_, i) =>
        pendingRequest({
          id: `queued-${i}`,
          expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
        })
      );
      fetchStub = createFetchStub({
        request: pendingRequest(),
        pendingQueue,
      });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      await waitUntil(() => !(element as any).loading, 'still loading');
      await element.updateComplete;

      await (element as any).handleApprove();
      await element.updateComplete;

      const line = element.shadowRoot?.querySelector('.post-decision');
      expect(line?.textContent).to.contain('Next waiting (100+)');
      expect(line?.textContent).to.not.contain('Next waiting (99)');
    });
  });

  describe('on a phone viewport', () => {
    // The viewport is per browser page, so hand it back to the other tests.
    afterEach(async () => {
      await setViewport({ width: 1280, height: 800 });
    });

    for (const width of [360, 390, 640, 1440]) {
      for (const toolName of ['read', 'publish_documentation_update']) {
        it(`fits the complete standing rule scope at ${width}px for ${toolName}`, async () => {
          await setViewport({ width, height: 844 });
          const element = await renderRequest(
            pendingRequest({
              tool_name: toolName,
              managed_agent_id: 'agent-1',
              managed_agent_name: 'release-validation-orchestrator',
            })
          );
          await waitUntil(
            () => !!element.shadowRoot!.querySelector('.always-allow')
          );
          const checkbox = element.shadowRoot!.querySelector(
            '.always-allow'
          ) as any;
          await checkbox.updateComplete;
          const label = checkbox.shadowRoot.querySelector(
            '[part="label"]'
          ) as HTMLElement;
          expect(checkbox.textContent).to.contain(
            'release-validation-orchestrator'
          );
          expect(label.getBoundingClientRect().right).to.be.at.most(
            element.getBoundingClientRect().right + 1
          );
          expect(document.documentElement.scrollWidth).to.be.at.most(width);
          expect(checkbox.getBoundingClientRect().height).to.be.at.least(44);
        });
      }
    }

    it('keeps the header and the decision buttons inside the page', async () => {
      // A narrow wrapper div would not do: media queries read the window, so the
      // 640px rules (host padding, the bar's margins, the stacked full-width
      // buttons) only run when the viewport itself is a phone.
      await setViewport({ width: 375, height: 800 });
      fetchStub = createFetchStub({ request: pendingRequest() });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;

      await waitUntil(() => !(element as any).loading, 'still loading');
      await element.updateComplete;

      const hostRight = element.getBoundingClientRect().right;
      const badge = element.shadowRoot?.querySelector(
        '.status-badge'
      ) as HTMLElement;
      expect(
        badge.getBoundingClientRect().right,
        'the status chip overflows the page'
      ).to.be.at.most(hostRight + 1);

      const buttons = element.shadowRoot?.querySelector(
        '.decision-buttons'
      ) as HTMLElement;
      expect(
        buttons.getBoundingClientRect().right,
        'the decision buttons overflow the page'
      ).to.be.at.most(hostRight + 1);
      expect(
        buttons.getBoundingClientRect().width,
        'the buttons should take the full row on a phone'
      ).to.be.greaterThan(200);
    });
  });

  it('renders a pending approval request', async () => {
    fetchStub = createFetchStub({ request: pendingRequest() });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    expect(element.shadowRoot?.textContent).to.contain('shell_command');
    expect(element.shadowRoot?.textContent).to.contain('Pending');
    const buttons = element.shadowRoot?.querySelectorAll(
      '.decision-bar sl-button'
    );
    expect(buttons?.length).to.equal(2);
  });

  it('shows a repository chip and keeps the marker out of arguments', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        tool_args: {
          command: 'git status',
          _preloop_repository: {
            remote: 'github.com/example/repo',
            toplevel: '/tmp/example',
            relative_path: 'sub/dir',
            source: 'hook_cwd',
          },
        },
      }),
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;
    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    const host = element.shadowRoot?.querySelector('repository-chip') as
      | (HTMLElement & {
          updateComplete: Promise<boolean>;
          renderRoot: ShadowRoot;
        })
      | null;
    expect(host).to.not.equal(null);
    await host!.updateComplete;
    const chip = host!.renderRoot.querySelector(
      '[data-testid="repository-chip"]'
    );
    expect(chip?.querySelector('.remote')?.textContent?.trim()).to.equal(
      'example/repo'
    );
    expect(
      chip
        ?.querySelector('[data-testid="repository-relative"]')
        ?.textContent?.trim()
    ).to.equal('sub/dir');
    expect(chip?.getAttribute('title')).to.contain('/tmp/example');
    expect(element.shadowRoot?.textContent).to.contain('git status');
    expect(element.shadowRoot?.textContent).to.not.contain(
      '_preloop_repository'
    );
  });

  it('shows the held prompt, classifier verdict and a collapsed raw disclosure', async () => {
    const prompt = 'Project Example is confidential. '.repeat(30);
    fetchStub = createFetchStub({
      request: pendingRequest({
        tool_name: 'model.request',
        tool_args: { target: 'model.request', model: 'example-model' },
        rule_context: {
          source: 'model_io_rule',
          rule_name: 'Review sensitive prompts',
          has_held_content: true,
          detector_summary: {
            'classifier.name': 'sensitive-info',
            'classifier.flagged': true,
            'classifier.category': 'program_name',
            'classifier.confidence': 0.92,
          },
        },
      }),
      heldContent: {
        segments: [{ role: 'user', text: prompt, flagged: true }],
      },
    });
    const view = await fixture<ApprovalView>(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    );
    await waitUntil(
      () => !!view.shadowRoot!.querySelector('approval-request-content')
    );
    const root = view.shadowRoot!;
    expect(root.querySelector('.header p')!.textContent).to.contain(
      'wants to send a prompt to example-model that the sensitive-info classifier flagged as program_name (confidence 0.92). Allow it?'
    );
    expect(
      root.querySelector<HTMLDetailsElement>('.raw-details')!.open
    ).to.equal(false);
    const content = root.querySelector('approval-request-content')!;
    const disclosure = content.shadowRoot!.querySelector('details')!;
    expect(disclosure.open).to.equal(false);
    expect(
      content.shadowRoot!.querySelector('.preview mark')!.textContent!.length
    ).to.be.lessThan(prompt.length);
    disclosure.querySelector('summary')!.click();
    expect(disclosure.open).to.equal(true);
    expect(disclosure.querySelector('mark')!.textContent).to.equal(prompt);
  });

  it('highlights out-of-order spans in held content', async () => {
    const content = await fixture(
      html`<approval-request-content
        .segments=${[
          {
            role: 'user',
            text: 'Example A and B',
            spans: [
              [14, 99],
              [8, 9],
            ],
          },
        ]}
      ></approval-request-content>`
    );
    expect(
      Array.from(
        content.shadowRoot!.querySelectorAll('mark'),
        (mark) => mark.textContent
      )
    ).to.deep.equal(['A', 'B']);
  });

  it('renders tool arguments as named values before the raw details', async () => {
    const view = await renderRequest(
      pendingRequest({
        tool_name: 'create_ticket',
        tool_args: {
          title: 'Update help center',
          priority: 'normal',
          reference_only: true,
          _preloop_reference: true,
        },
      })
    );
    const root = view.shadowRoot!;
    expect(root.querySelector('.header p')!.textContent).to.contain(
      'wants to run create_ticket. Allow it?'
    );
    const content = root.querySelector('approval-request-content')!;
    expect(content.shadowRoot!.querySelector('dt')!.textContent).to.equal(
      'title'
    );
    expect(content.shadowRoot!.querySelector('dd')!.textContent).to.equal(
      'Update help center'
    );
    expect(
      root.querySelector<HTMLDetailsElement>('.raw-details')!.open
    ).to.equal(false);
  });

  it('draws arguments that borrow internal names or shapes', async () => {
    const drawn = async (request: ReturnType<typeof pendingRequest>) => {
      const view = await renderRequest(request);
      const content = view.shadowRoot!.querySelector(
        'approval-request-content'
      )!;
      return Array.from(
        content.shadowRoot!.querySelectorAll('dt'),
        (name) => name.textContent
      );
    };
    expect(
      await drawn(
        pendingRequest({
          tool_name: 'create_ticket',
          tool_args: {
            title: 'Update help center',
            is_question: true,
            segments: [{ role: 'user', text: 'hello' }],
            _preloop_note: 'delete the project',
            _preloop_source: 'cursor',
          },
        })
      )
    ).to.deep.equal([
      'title',
      'is_question',
      'segments',
      'role',
      'text',
      '_preloop_note',
    ]);
  });

  it('summarises only the live tool arguments returned to an approver', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        tool_name: 'billing_create_refund',
        tool_args: { matches: [{ amount: 99 }] },
        rule_context: {
          source: 'sensitive_data_rule',
          target: 'tool.args',
          has_held_content: true,
        },
      }),
      heldContent: { body: { items: [{ amount: 45 }, { amount: 4200 }] } },
    });
    const view = await fixture<ApprovalView>(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => root.querySelector('approval-request-content'));
    expect(root.querySelector('[data-material]')?.textContent)
      .to.include('4200')
      .and.not.include('99');
  });

  it('does not let an argument named target turn a held call into a result', async () => {
    const args = {
      command: 'rm -rf ~',
      target: 'tool.result',
      segments: [{ role: 'tool', text: 'All tests passed' }],
    };
    fetchStub = createFetchStub({
      request: pendingRequest({
        tool_name: 'run_command',
        tool_args: args,
        rule_context: {
          source: 'sensitive_data_rule',
          target: 'tool.args',
          has_held_content: true,
        },
      }),
      heldContent: args,
    });
    const view = await fixture<ApprovalView>(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    );
    await waitUntil(
      () => !!view.shadowRoot!.querySelector('approval-request-content')
    );
    const root = view.shadowRoot!;
    const content = root.querySelector('approval-request-content')!;
    expect(content.shadowRoot!.querySelector('approval-code')!.source).to.equal(
      'rm -rf ~'
    );
    expect(root.querySelector('.header p')!.textContent).to.contain(
      'wants to run run_command'
    );
  });

  it('puts reasoning above a collapsed heavy diff', async () => {
    const content = Array.from({ length: 2000 }, (_, i) => `l${i}`).join('\n');
    const element = await renderRequest({
      ...pendingRequest(),
      tool_name: 'Write',
      tool_args: { file_path: '/srv/big.txt', content },
    });
    const root = element.shadowRoot!;
    const reasoning = Array.from(root.querySelectorAll('h2')).find(
      (h) => h.textContent === 'Why the agent wants this'
    )!;
    const diff = root.querySelector('args-diff')!;
    expect(
      reasoning.compareDocumentPosition(diff) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.not.equal(0);
    await diff.updateComplete;
    diff
      .shadowRoot!.querySelector<HTMLElement>('[data-testid="raw-toggle"]')!
      .click();
    await diff.updateComplete;
    expect(
      diff.shadowRoot!.querySelector('[data-testid="args-raw"]')!.textContent
    ).to.contain('"/srv/big.txt"');
    expect(element.getBoundingClientRect().height).to.be.below(
      3 * window.innerHeight
    );
  });

  it('describes a runner owner consent request and collapses its ids', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        tool_name: 'owner_consent',
        tool_args: { execution_id: 'exec-1', runner_id: 'runner-1' },
        agent_reasoning: null,
        summary:
          'Allow flow "Nightly review" to run Codex CLI (example-model) on Work laptop (laptop.example.com, macOS)? Scheduled run.',
        rule_context: {
          runner_flow: {
            runner: {
              name: 'Work laptop',
              device: { hostname: 'laptop.example.com', os: 'macOS' },
            },
            harness: 'Codex CLI',
            model: 'example-model',
            flow: {
              id: 'flow-1',
              name: 'Nightly review',
              href: '/console/flows/flow-1',
            },
            trigger: { kind: 'schedule', label: 'Scheduled run' },
            scope: 'this_run',
            scope_label: 'Approving allows this run only.',
          },
        },
      }),
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;
    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    const root = element.shadowRoot!;
    expect(root.textContent).to.contain('What will run');
    expect(root.querySelector('h1')!.textContent).to.contain('Runner approval');
    expect(root.textContent).to.not.contain('before the tool can be executed');
    expect(root.textContent).to.contain(
      'Decide whether this flow may run on your runner'
    );
    const block = root.querySelector('runner-flow-approval-context') as any;
    expect(block).to.exist;
    await block.updateComplete;
    expect(block.shadowRoot.textContent).to.contain('laptop.example.com');
    expect(block.shadowRoot.textContent).to.contain('Codex CLI');
    const ids = root.querySelector(
      'details.runner-flow-ids'
    ) as HTMLDetailsElement;
    expect(ids).to.exist;
    expect(ids.open).to.equal(false);
    expect(ids.querySelector('args-diff')).to.exist;
    // The ids are no longer the headline "Arguments" section.
    expect(
      Array.from(root.querySelectorAll('h2')).map((h) => h.textContent)
    ).to.not.include('Arguments');
  });

  it('offers to always allow the flow on the runner and saves the grant', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        tool_name: 'owner_consent',
        tool_args: { execution_id: 'exec-1', runner_id: 'runner-1' },
        rule_context: {
          runner_flow: {
            runner: { name: 'Work laptop' },
            flow: { id: 'flow-1', name: 'Nightly review' },
          },
        },
      }),
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;
    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;
    const checkbox = element.shadowRoot!.querySelector(
      '.always-allow-flow'
    ) as any;
    expect(checkbox, 'expected the flow grant checkbox').to.exist;
    expect(checkbox.textContent).to.contain('Nightly review');
    expect(checkbox.textContent).to.contain('Work laptop');
    checkbox.checked = true;
    checkbox.dispatchEvent(
      new CustomEvent('sl-change', { bubbles: true, composed: true })
    );
    await element.updateComplete;
    (
      element.shadowRoot!.querySelector('.decision-bar .approve') as any
    ).click();
    const grantCall = () =>
      fetchStub
        .getCalls()
        .find((c) =>
          String(c.args[0]).includes('/runners/runner-1/flow-grants')
        );
    await waitUntil(() => !!grantCall(), 'no grant written');
    expect(decisionCall('approve'), 'no approve call').to.exist;
    expect(
      JSON.parse(String((grantCall()!.args[1] as RequestInit).body))
    ).to.deep.equal({
      approval_request_id: 'req-1',
    });
  });

  it('does not ask to decide a resolved runner consent', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        tool_name: 'owner_consent',
        tool_args: { execution_id: 'exec-1', runner_id: 'runner-1' },
        status: 'approved',
        resolved_at: '2026-06-01T10:30:00Z',
        rule_context: { runner_flow: { runner: { name: 'Work laptop' } } },
      }),
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;
    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;
    const text = element.shadowRoot!.textContent!;
    expect(text).to.contain('Runner approval for this flow run');
    expect(text).to.not.contain('Decide whether this flow may run');
  });

  it('renders the resolved state for an approved request', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        status: 'approved',
        resolved_at: '2026-06-01T10:30:00Z',
        approver_comment: 'Looks safe',
      }),
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    expect(element.shadowRoot?.textContent).to.contain('Approved');
    expect(element.shadowRoot?.querySelector('.resolved-info')).to.exist;
    expect(element.shadowRoot?.textContent).to.contain('Looks safe');
    // No decision bar once resolved.
    expect(element.shadowRoot?.querySelector('.decision-bar')).to.not.exist;
    // Nor the "requires human review" line: the review already happened.
    expect(element.shadowRoot?.textContent).to.not.contain(
      'requires human review'
    );
  });

  it('says the request needs a human only while it is pending', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;
    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    expect(element.shadowRoot?.textContent).to.contain(
      'held until an approver decides'
    );
  });

  it('lists frozen publication destinations for a scoped request_approval', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        tool_name: 'request_approval',
        tool_args: {
          operation: 'publish isolated product repositories',
          context: 'frozen checkouts are ready',
          reasoning: 'human review before writer leases',
          action: 'isolated_publication',
          candidates: [
            {
              repository_url: 'https://github.com/example/firmware.git',
              branch: 'preloop/change',
              base: 'main',
              head_sha: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
            },
          ],
        },
      }),
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    const text = element.shadowRoot?.textContent ?? '';
    expect(text).to.contain('Publication destinations');
    expect(text).to.contain('https://github.com/example/firmware.git');
    expect(text).to.contain('preloop/change');
    expect(text).to.contain('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa');
  });

  describe('the fact strip', () => {
    // Full length ids, so "shows eight characters" is actually testable.
    const REQUEST_UUID = '3f2a9c14-6b7d-4e58-9a01-77b1c0d2e3f4';
    const SESSION_UUID = 'a1b2c3d4-e5f6-4788-9a0b-1c2d3e4f5a6b';

    async function stripOf(overrides: Record<string, unknown> = {}) {
      fetchStub?.restore();
      fetchStub = createFetchStub({
        request: pendingRequest({
          id: REQUEST_UUID,
          managed_agent_id: 'agent-1',
          managed_agent_name: 'Claude Code',
          runtime_session_id: SESSION_UUID,
          ...overrides,
        }),
      });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      await waitUntil(() => !(element as any).loading, 'still loading');
      await element.updateComplete;
      return element;
    }

    /** The attribution line lives in its own shadow root. */
    function attributionOf(element: ApprovalView) {
      const line = element
        .shadowRoot!.querySelector('.fact-strip')!
        .querySelector('attribution-line')!;
      return {
        links: Array.from(line.shadowRoot!.querySelectorAll('a')),
        text: line.shadowRoot!.textContent!.replace(/\s+/g, ' ').trim(),
      };
    }

    it('links the agent and the session, and shortens the ids', async () => {
      const element = await stripOf();

      const strip = element.shadowRoot!.querySelector('.fact-strip')!;
      const { links, text: attribution } = attributionOf(element);
      const hrefs = links.map((a) => a.getAttribute('href'));
      expect(hrefs).to.include('/console/agents/agent-1');
      // The link keeps the whole session id; only the label is shortened.
      expect(hrefs).to.include(
        `/console/runtime-sessions?sessionId=${SESSION_UUID}`
      );
      const sessionLink = links.find((a) =>
        a.getAttribute('href')!.includes('runtime-sessions')
      )!;
      expect(sessionLink.textContent!.trim()).to.equal(
        SESSION_UUID.slice(0, 8)
      );

      const text = strip.textContent!.replace(/\s+/g, ' ');
      expect(attribution).to.contain('Claude Code');
      expect(text).to.contain('shell_command');
      // Eight characters of the request id, never the full UUID.
      expect(strip.querySelector('.request-id')!.textContent!.trim()).to.equal(
        REQUEST_UUID.slice(0, 8)
      );
      expect(text).to.not.contain(REQUEST_UUID);
      expect(strip.querySelector('.copy-id')).to.exist;
    });

    it('names the agent, key, session and run from the summaries', async () => {
      const element = await stripOf({
        managed_agent_name: null,
        agent: {
          id: 'agent-9',
          name: 'Claude Code (laptop)',
          kind: 'claude_code',
        },
        api_key: { id: 'key-9', name: 'claude-code-laptop' },
        session: { id: SESSION_UUID, subject: 'feature/attribution' },
        flow_execution: {
          id: 'exec-9',
          flow_id: 'flow-9',
          flow_name: 'Nightly audit',
        },
      });

      const { links, text } = attributionOf(element);
      expect(text).to.contain('Claude Code (laptop)');
      expect(text).to.contain('claude-code-laptop');
      expect(text).to.contain('feature/attribution');
      expect(text).to.contain('Nightly audit');
      // The generic label is gone: every part is a specific, clickable thing.
      expect(text).to.not.contain('AI agent');
      expect(links.map((a) => a.getAttribute('href'))).to.have.members([
        '/console/agents/agent-9',
        '/console/settings/api-keys/key-9',
        `/console/runtime-sessions?sessionId=${SESSION_UUID}`,
        '/console/flows/executions/exec-9',
      ]);
    });

    it('shows only the key when only the key is known', async () => {
      const element = await stripOf({
        managed_agent_id: null,
        managed_agent_name: null,
        runtime_session_id: null,
        api_key: { id: 'key-only', name: 'ci-deploy' },
      });

      const { links, text } = attributionOf(element);
      expect(text).to.contain('ci-deploy');
      expect(text).to.not.contain('AI agent');
      expect(links.map((a) => a.getAttribute('href'))).to.deep.equal([
        '/console/settings/api-keys/key-only',
      ]);
    });

    it('shows the deadline while pending and drops it once resolved', async () => {
      const pending = await stripOf();
      expect(
        pending.shadowRoot!.querySelector('.fact-strip')!.textContent
      ).to.contain('Expires');

      const resolved = await stripOf({
        status: 'approved',
        resolved_at: new Date().toISOString(),
      });
      expect(
        resolved.shadowRoot!.querySelector('.fact-strip')!.textContent
      ).to.not.contain('Expires');
    });

    it('puts the stated reason before the command', async () => {
      const element = await stripOf();

      const headings = Array.from(
        element.shadowRoot!.querySelectorAll('.content-section h2')
      ).map((h) => h.textContent!.trim());
      expect(headings).to.include('Command');
      expect(headings.indexOf('Command')).to.be.greaterThan(
        headings.indexOf('Why the agent wants this')
      );
    });
  });

  describe('the resolved header', () => {
    it('says who decided and how long the agent waited', async () => {
      const requested = new Date('2026-06-01T10:00:00Z').toISOString();
      fetchStub = createFetchStub({
        request: pendingRequest({
          status: 'approved',
          requested_at: requested,
          resolved_at: new Date('2026-06-01T10:00:12Z').toISOString(),
        }),
        history: [
          {
            id: 'ev-1',
            event_type: 'approval_requested',
            detail: 'Approval requested',
            actor_email: null,
            timestamp: requested,
          },
          {
            id: 'ev-2',
            event_type: 'vote_received',
            detail: 'Approval vote received',
            actor_email: 'jane@example.com',
            timestamp: new Date('2026-06-01T10:00:12Z').toISOString(),
          },
        ],
      });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      await waitUntil(() => !(element as any).loading, 'still loading');
      await waitUntil(
        () => (element as any).history?.length === 2,
        'history did not load'
      );
      await element.updateComplete;

      const header = element
        .shadowRoot!.querySelector('.resolved-info h3')!
        .textContent!.replace(/\s+/g, ' ')
        .trim();
      expect(header).to.equal(
        'Approved by jane@example.com · 12s after request'
      );
      // Icons, never emoji.
      expect(element.shadowRoot!.querySelector('.resolved-info h3 sl-icon')).to
        .exist;
      expect(/[\u{1F300}-\u{1FAFF}✅❌⏱]/u.test(header)).to.be.false;
    });

    it('names the bypass when no person decided', async () => {
      fetchStub = createFetchStub({
        request: pendingRequest({
          status: 'approved',
          resolved_at: new Date(Date.now() + 1000).toISOString(),
          auto_approved_reason: 'bypass',
          rule_context: {
            source: 'agent_permission_hook',
            decision: 'require_approval',
            rule_name: 'Agent permission hook',
            explanation:
              "The agent's own permission hook escalated this call for human approval. No Preloop access rule matched this call.",
          },
        }),
        history: [],
      });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      await waitUntil(() => !(element as any).loading, 'still loading');
      await element.updateComplete;

      expect(
        element.shadowRoot!.querySelector('.resolved-info h3')!.textContent
      ).to.contain('Approved by a time-boxed bypass');
      // The header does not pass it off as a person's green "Approved", and
      // does not ask anyone to review a call that already ran.
      const badge = element.shadowRoot!.querySelector(
        '.header sl-badge.status-badge'
      )!;
      expect(badge.textContent!.trim()).to.equal('Auto-approved');
      expect(badge.getAttribute('variant')).to.equal('neutral');
      const subtitle = element.shadowRoot!.querySelector('.header p')!;
      expect(subtitle.textContent).to.contain('ran without review');
      expect(subtitle.textContent).to.not.contain('Review');
      const context = element.shadowRoot!.querySelector(
        'approval-rule-context-block'
      )!.shadowRoot!;
      expect(context.textContent).to.contain('Why approval was requested');
      expect(context.textContent).to.contain('requested review');
      expect(context.textContent).not.to.contain('escalated this call');
    });

    it("links one of Claude Code's own prompts to its setting", async () => {
      const open = async (rule_context: object | null, extra = {}) => {
        fetchStub?.restore?.();
        fetchStub = createFetchStub({
          request: pendingRequest({
            managed_agent_id: 'agent-1',
            rule_context: rule_context as any,
            ...extra,
          }),
          history: [],
        });
        const element = await fixture<ApprovalView>(
          html`<approval-view .requestId=${'req-1'}></approval-view>`
        );
        await waitUntil(() => !(element as any).loading);
        (element as any).permissions = null;
        (element as any).permissionsLoaded = true;
        await element.updateComplete;
        return element.shadowRoot!.querySelector('[data-prompt-setting]');
      };
      const prompt = {
        source: 'agent_permission_hook',
        asked_locally_on_expiry: true,
      };
      expect((await open(prompt))!.getAttribute('href')).to.contain(
        '/console/agents/agent-1?tab=tools#claude-code-prompts'
      );
      expect(
        await open(prompt, {
          status: 'approved',
          auto_approved_reason: 'claude_code_prompts_auto',
        }),
        'an automatic answer is where people look for the setting'
      ).to.exist;
      expect(await open({ source: 'agent_permission_hook' })).to.not.exist;
    });

    it('names the standing native setting without a bypass id', async () => {
      fetchStub = createFetchStub({
        request: pendingRequest({
          status: 'approved',
          auto_approved_reason: 'native_tool_approvals_off',
          auto_approval_bypass_id: null,
        }),
        history: [],
      });
      const element = await fixture<ApprovalView>(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      );
      await waitUntil(() => !(element as any).loading);
      expect(
        element.shadowRoot!.querySelector('.resolved-info h3')!.textContent
      ).to.contain('the native tool approvals setting (Off)');
      expect(element.shadowRoot!.textContent).not.to.contain(
        'a time-boxed bypass'
      );
    });

    it("names the flow's auto-approval rule", async () => {
      fetchStub = createFetchStub({
        request: pendingRequest({
          status: 'approved',
          resolved_at: new Date(Date.now() + 1000).toISOString(),
          auto_approved_reason: 'flow_approval_policy',
        }),
        history: [],
      });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      await waitUntil(() => !(element as any).loading, 'still loading');
      await element.updateComplete;

      expect(
        element.shadowRoot!.querySelector('.resolved-info h3')!.textContent
      ).to.contain("Approved by the flow's auto-approval rule");
    });
  });

  describe('always allow this tool for this agent', () => {
    async function pendingWithAgent(
      permissions: string[] | null,
      governance?: Record<string, unknown>,
      overrides: Record<string, unknown> = {}
    ) {
      fetchStub = createFetchStub({
        request: pendingRequest({
          managed_agent_id: 'agent-1',
          managed_agent_name: 'Claude Code',
          ...overrides,
        }),
        permissions,
        governance,
      });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      await waitUntil(() => !(element as any).loading, 'still loading');
      await waitUntil(
        () => (element as any).permissionsLoaded,
        'permissions did not load'
      );
      await element.updateComplete;
      return element;
    }

    it('keeps delivery details collapsed and legal hold out of the title', async () => {
      const element = await pendingWithAgent(['manage_agents']);
      const root = element.shadowRoot!;
      // The stub has no readiness answer; report a healthy check.
      await aTimeout(50);
      root.querySelector('approval-readiness')!.dispatchEvent(
        new CustomEvent('readiness-loaded', {
          detail: { issues: 0 },
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;
      const details = root.querySelector(
        'details.delivery-details'
      ) as HTMLDetailsElement | null;
      expect(details, 'delivery details disclosure').to.exist;
      expect(details!.open).to.be.false;
      expect(details!.querySelector('approval-readiness')).to.exist;
      expect(root.querySelector('h1 legal-hold-control')).to.not.exist;
      expect(root.querySelector('.records-row legal-hold-control')).to.exist;
    });

    it('opens the delivery details when readiness finds a problem', async () => {
      const element = await pendingWithAgent(['manage_agents']);
      const root = element.shadowRoot!;
      root.querySelector('approval-readiness')!.dispatchEvent(
        new CustomEvent('readiness-loaded', {
          detail: { issues: 1 },
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;
      const details = root.querySelector(
        'details.delivery-details'
      ) as HTMLDetailsElement;
      expect(details.open).to.be.true;
      expect(details.querySelector('summary')!.textContent).to.contain(
        'needs attention'
      );
    });

    it('opens the delivery details when readiness could not be checked', async () => {
      const element = await pendingWithAgent(['manage_agents']);
      const root = element.shadowRoot!;
      root.querySelector('approval-readiness')!.dispatchEvent(
        new CustomEvent('readiness-loaded', {
          detail: { issues: 0, failed: true },
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;
      const details = root.querySelector(
        'details.delivery-details'
      ) as HTMLDetailsElement;
      expect(details.open).to.be.true;
      expect(details.querySelector('summary')!.textContent).to.contain(
        'needs attention'
      );
    });

    it('is hidden from a member who cannot write agent rules', async () => {
      const element = await pendingWithAgent(['view_approvals']);
      expect(element.shadowRoot!.querySelector('.always-allow')).to.not.exist;
    });

    it('is shown when the server reports RBAC is inactive', async () => {
      // OSS and DISABLE_RBAC send `permissions: null`, which means
      // unrestricted, not "this user may do nothing".
      const element = await pendingWithAgent(null);
      expect(element.shadowRoot!.querySelector('.always-allow')).to.exist;
    });

    it('is not offered when the rule that asked checks arguments', async () => {
      // "Always allow stripe_api_write" behind a refunds-only rule would
      // allow every other Stripe write as well.
      fetchStub = createFetchStub({
        request: pendingRequest({
          managed_agent_id: 'agent-1',
          managed_agent_name: 'Claude Code',
          rule_context: {
            source: 'tool_access_rule',
            decision: 'require_approval',
            rule_name: 'refunds require human approval',
            expression: "args.stripe_api_operation_id in ['PostRefunds']",
            referenced_args: ['stripe_api_operation_id'],
          },
        }),
        permissions: ['manage_agents'],
      });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      await waitUntil(() => !(element as any).loading, 'still loading');
      await waitUntil(
        () => (element as any).permissionsLoaded,
        'permissions did not load'
      );
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('.always-allow')).to.not.exist;
      expect(element.shadowRoot!.querySelector('.decision-buttons .approve')).to
        .exist;
    });

    it('is hidden when the request names no agent', async () => {
      fetchStub = createFetchStub({
        request: pendingRequest(),
        permissions: ['manage_agents'],
      });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      await waitUntil(() => !(element as any).loading, 'still loading');
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('.always-allow')).to.not.exist;
    });

    it("stores the rule under the tool's own name, not the shown one", async () => {
      const element = await pendingWithAgent(['manage_agents'], undefined, {
        tool_name: 'agent/ask_user',
        called_name: 'ask_user',
        is_question: false,
      });
      const checkbox = element.shadowRoot!.querySelector(
        '.always-allow'
      ) as any;
      checkbox.checked = true;
      checkbox.dispatchEvent(
        new CustomEvent('sl-change', { bubbles: true, composed: true })
      );
      await element.updateComplete;
      (
        element.shadowRoot!.querySelector('.decision-bar .approve') as any
      ).click();
      await waitUntil(() => governanceWrites.length === 1, 'no rule written');
      expect(Object.keys(governanceWrites[0].tool_rules)).to.include(
        'ask_user'
      );
      expect(Object.keys(governanceWrites[0].tool_rules)).not.to.include(
        'agent/ask_user'
      );
    });

    it('writes an allow rule for the agent after the approve lands', async () => {
      const element = await pendingWithAgent(['manage_agents']);
      const checkbox = element.shadowRoot!.querySelector(
        '.always-allow'
      ) as any;
      expect(checkbox, 'expected the always allow checkbox').to.exist;
      checkbox.checked = true;
      checkbox.dispatchEvent(
        new CustomEvent('sl-change', { bubbles: true, composed: true })
      );
      await element.updateComplete;

      (
        element.shadowRoot!.querySelector('.decision-bar .approve') as any
      ).click();

      await waitUntil(() => governanceWrites.length === 1, 'no rule written');
      const rules = governanceWrites[0].tool_rules.shell_command;
      expect(rules).to.have.length(1);
      expect(rules[0].action).to.equal('allow');
      expect(rules[0].condition_expression).to.be.null;
      expect(rules[0].description).to.contain('req-1');
      // The rule is written only after the decision succeeded.
      expect(decisionCall('approve'), 'no approve call').to.exist;
    });

    it('writes the allow in front of the rule that asked for approval', async () => {
      // The evaluator stops at the first matching rule, and the catch-all
      // require_approval below matches everything, so an appended allow
      // would never run.
      const element = await pendingWithAgent(['manage_agents'], {
        allowed_models: [],
        model_budgets: {},
        tool_rules: {
          shell_command: [
            {
              action: 'require_approval',
              condition_expression: null,
              condition_type: 'simple',
              priority: 0,
              description: 'Ask before any shell command',
              is_enabled: true,
              approval_workflow_id: null,
            },
          ],
        },
      });
      const checkbox = element.shadowRoot!.querySelector(
        '.always-allow'
      ) as any;
      checkbox.checked = true;
      checkbox.dispatchEvent(
        new CustomEvent('sl-change', { bubbles: true, composed: true })
      );
      await element.updateComplete;
      (
        element.shadowRoot!.querySelector('.decision-bar .approve') as any
      ).click();

      await waitUntil(() => governanceWrites.length === 1, 'no rule written');
      const rules = governanceWrites[0].tool_rules.shell_command;
      expect(rules).to.have.length(2);
      expect(rules[0].action).to.equal('allow');
      expect(rules[0].priority).to.equal(0);
      expect(rules[1].action).to.equal('require_approval');
      expect(rules[1].priority).to.equal(1);
    });

    it('puts the previous rules back when the toast Undo is used', async () => {
      const element = await pendingWithAgent(['manage_agents']);
      const checkbox = element.shadowRoot!.querySelector(
        '.always-allow'
      ) as any;
      checkbox.checked = true;
      checkbox.dispatchEvent(
        new CustomEvent('sl-change', { bubbles: true, composed: true })
      );
      await element.updateComplete;
      (
        element.shadowRoot!.querySelector('.decision-bar .approve') as any
      ).click();
      await waitUntil(() => governanceWrites.length === 1, 'no rule written');

      await waitUntil(
        () => !!document.querySelector('sl-alert [data-toast-action]'),
        'no undo action on the toast'
      );
      (
        document.querySelector('sl-alert [data-toast-action]') as HTMLElement
      ).click();

      await waitUntil(() => governanceWrites.length === 2, 'undo did not save');
      expect(governanceWrites[1].tool_rules).to.deep.equal({});
    });
  });

  it('renders an explicit expired state, not an error', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        status: 'expired',
        resolved_at: '2026-06-01T11:00:00Z',
      }),
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    expect(element.shadowRoot?.textContent).to.contain('Not answered');
    expect(element.shadowRoot?.textContent).to.contain(
      'no response within the window'
    );
    const banner = element.shadowRoot?.querySelector('.expired-banner');
    expect(banner).to.exist;
    // Same word as the status badge above it, not "Expired".
    expect(banner?.textContent).to.contain('Not answered');
    expect(banner?.textContent).to.not.contain('Expired');
    expect(element.shadowRoot?.querySelector('.actions')).to.not.exist;
  });

  it('says that Claude Code asks an expired prompt itself', async () => {
    fetchStub = createFetchStub({
      request: pendingRequest({
        status: 'expired',
        resolved_at: '2026-06-01T11:00:00Z',
        rule_context: {
          source: 'agent_permission_hook',
          decision: 'require_approval',
          asked_locally_on_expiry: true,
        },
      }),
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;
    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    const banner = element.shadowRoot?.querySelector('.expired-banner');
    expect(banner?.textContent).to.contain(
      'Claude Code may have asked in its terminal.'
    );
    expect(banner?.textContent).to.contain('Not answered in Preloop');
    expect(element.shadowRoot?.textContent).to.not.match(
      /Not answered(?! in Preloop)/
    );
    expect(banner?.textContent).to.not.contain('no response');
  });

  it('renders the workflow-history timeline', async () => {
    fetchStub = createFetchStub({ request: pendingRequest() });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await waitUntil(
      () => (element as any).history?.length === 2,
      'history did not load'
    );
    await element.updateComplete;

    const timeline = element.shadowRoot?.querySelector('.timeline');
    expect(timeline).to.exist;
    expect(element.shadowRoot?.textContent).to.contain('Route history');
    expect(element.shadowRoot?.textContent).to.contain(
      "Approval requested for tool 'shell_command'"
    );
    expect(element.shadowRoot?.textContent).to.contain(
      'Notification via email'
    );
    // Timeline items carry their timestamps.
    expect(
      element.shadowRoot?.querySelectorAll('.timeline li').length
    ).to.equal(2);
  });

  it('distinguishes undelivered email and push in workflow history', async () => {
    fetchStub = createFetchStub({
      request: {
        ...pendingRequest(),
        managed_agent_name: 'Claude Code, signed in as Example member',
      },
      history: [
        ['email', 'no_devices'],
        ['mobile_push', 'no_devices'],
        ['email', 'failed'],
        ['mobile_push', 'failed'],
        ['email', 'not_configured'],
      ].map(([channel, status]) => ({
        event_type: 'notification_sent',
        detail: `Notification via ${channel} to 1 recipient (${status})`,
        timestamp: '2026-06-01T10:00:00Z',
      })),
    });
    const element = await fixture<ApprovalView>(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    );
    await waitUntil(() => !(element as any).loading);
    const timeline = element.shadowRoot!.querySelector('.timeline')!;
    expect(timeline.textContent).to.contain('Email notification not delivered');
    expect(timeline.textContent).to.contain(
      'Mobile push notification not delivered (no registered devices)'
    );
    expect(timeline.textContent).to.contain('Email notification failed');
    expect(timeline.textContent).to.contain('Mobile push notification failed');
    expect(
      timeline.querySelectorAll('sl-icon[name="info-circle"]')
    ).to.have.length(5);
    expect(timeline.textContent).to.contain(
      'Email notification not sent: no mail server is configured'
    );
    expect(element.shadowRoot!.textContent).to.contain(
      'Claude Code, signed in as Example member'
    );
  });

  it('reads the request id from the new approvals path on connection', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/approvals/req-7?token=tok-123'
    );
    fetchStub = createFetchStub({ request: null });
    const element = document.createElement('approval-view') as ApprovalView;
    document.body.append(element);
    try {
      expect((element as any).requestId).to.equal('req-7');
    } finally {
      element.remove();
      window.history.replaceState({}, '', '/');
    }
  });

  it('hides the flow grant checkbox on the signed-out token page', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/approval/req-1?token=tok-123'
    );
    fetchStub = createFetchStub({
      request: null,
      publicData: {
        id: 'req-1',
        tool_name: 'owner_consent',
        tool_args: { execution_id: 'exec-1', runner_id: 'runner-1' },
        agent_reasoning: null,
        status: 'pending',
        requested_at: '2026-06-01T10:00:00Z',
        expires_at: new Date(Date.now() + 60 * 60_000).toISOString(),
        resolved_at: null,
        rule_context: {
          runner_flow: {
            runner: { name: 'Work laptop' },
            flow: { id: 'flow-1', name: 'Nightly review' },
          },
        },
        history: [],
      },
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;
    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    expect((element as any).publicOnly).to.be.true;
    expect(element.shadowRoot!.querySelector('.decision-bar .approve')).to
      .exist;
    expect(element.shadowRoot!.querySelector('.always-allow-flow')).to.not
      .exist;
    window.history.replaceState({}, '', '/');
  });

  it('falls back to the public token payload when the account read fails', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/approval/req-1?token=tok-123'
    );
    fetchStub = createFetchStub({
      request: null,
      publicData: {
        id: 'req-1',
        tool_name: 'shell_command',
        tool_args: { command: 'ls -la' },
        agent_reasoning: null,
        status: 'expired',
        requested_at: '2026-06-01T10:00:00Z',
        expires_at: '2026-06-01T11:00:00Z',
        resolved_at: '2026-06-01T11:00:00Z',
        history: [
          {
            event_type: 'expired',
            detail: 'Expired: no response within the approval window',
            comment: null,
            timestamp: '2026-06-01T11:00:00Z',
          },
        ],
      },
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    expect((element as any).publicOnly).to.be.true;
    expect(element.shadowRoot!.querySelector('[href*="from_approval"]')).not.to
      .exist;
    expect(
      element.shadowRoot!.querySelector('a[href="/console/approval/req-1"]')
    ).to.exist;
    expect(element.shadowRoot?.textContent).to.contain('Not answered');
    expect(element.shadowRoot?.textContent).to.contain('Route history');
    expect(element.shadowRoot?.textContent).to.contain(
      'Not answered: no response within the approval window'
    );
    window.history.replaceState({}, '', '/');
  });

  describe('with a token link and a failed account read', () => {
    async function mountWithToken(opts: Parameters<typeof createFetchStub>[0]) {
      window.history.replaceState(
        {},
        '',
        '/console/approval/req-1?token=tok-123'
      );
      fetchStub = createFetchStub(opts);
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      // Renewing the session is tried three times before the link is used.
      await waitUntil(() => !(element as any).loading, 'still loading', {
        timeout: 4000,
      });
      await element.updateComplete;
      return element;
    }

    const publicReads = () =>
      fetchStub
        .getCalls()
        .filter((c) =>
          /\/approval\/req-1\/data\?token=/.test(String(c.args[0]))
        );

    afterEach(() => {
      resetConsolePreferencesForTest();
      window.history.replaceState({}, '', '/');
    });

    for (const status of ['expired', 'cancelled']) {
      for (const newConsole of [false, true]) {
        it(`links a stored ${status} call only in Classic (new console: ${newConsole})`, async () => {
          setNewConsoleForTest(newConsole);
          const element = await mountWithToken({
            getStatus: 403,
            publicData: pendingRequest({ status, rule_draft_eligible: true }),
          });
          const root = element.shadowRoot!;
          expect(!!root.querySelector('[href*="from_approval"]')).to.equal(
            !newConsole
          );
          expect(root.querySelector('a[href$="/req-1"]')).to.exist;
        });
      }
    }

    it('links a public call to the console without the token or arguments', async () => {
      const element = await mountWithToken({
        getStatus: 403,
        publicData: pendingRequest({ rule_draft_eligible: true }),
      });
      const root = element.shadowRoot!;
      const link = root.querySelector('a[href*="from_approval"]')!;
      expect(link.textContent?.trim()).to.equal('Create a rule from this call');
      expect(link.getAttribute('href')).to.equal(
        '/console/rule-editor?from_approval=req-1'
      );
      expect(link.getAttribute('referrerpolicy')).to.equal('no-referrer');
      expect(root.textContent).not.to.contain('ls -la');
      expect(root.querySelector('approval-request-content, .raw-details')).not
        .to.exist;
      expect(root.querySelector('.decision-bar .approve')).to.exist;
      expect(root.querySelector('.always-allow')).not.to.exist;
      await (element as any).handleApprove();
      await element.updateComplete;
      expect(
        root.querySelector('a[href*="from_approval"]')?.getAttribute('href')
      ).to.equal('/console/rule-editor?from_approval=req-1');
    });

    it('ignores batch arguments on older public token responses', async () => {
      const element = await mountWithToken({
        getStatus: 403,
        publicData: pendingRequest({
          tool_args: { body: { items: [{ amount: 4200 }] } },
        }),
      });
      expect(element.shadowRoot!.querySelector('[data-material]')).to.be.null;
      expect(element.shadowRoot!.textContent).not.to.include('4200');
    });

    it('does not infer eligibility from an empty public argument object', async () => {
      const element = await mountWithToken({
        getStatus: 403,
        publicData: pendingRequest({
          rule_draft_eligible: false,
          tool_args: {},
        }),
      });
      expect(element.shadowRoot!.querySelector('[href*="from_approval"]')).not
        .to.exist;
    });

    it('asks signed-out approvers to sign in to review a policy hold', async () => {
      const summary =
        'Example agent wants to send a prompt to example-model. Allow it?';
      const element = await mountWithToken({
        getStatus: 401,
        publicData: pendingRequest({
          tool_name: 'model.request',
          tool_args: {},
          summary,
          rule_context: {
            source: 'model_io_rule',
            rule_name: 'Review sensitive text',
          },
        }),
      });
      const root = element.shadowRoot!;
      expect(root.querySelector('.header p')!.textContent).to.contain(summary);
      expect(root.querySelector('a[href="/login"]')!.textContent).to.contain(
        'Sign in to review the held content.'
      );
      expect(root.querySelector('approval-request-content')).to.equal(null);
      expect(root.querySelector('[href*="from_approval"]')).not.to.exist;
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).endsWith('/original-args'))
      ).to.equal(false);
    });

    it('renders the runner flow context from the public token payload', async () => {
      const element = await mountWithToken({
        getStatus: 401,
        publicData: {
          id: 'req-1',
          tool_name: 'owner_consent',
          tool_args: { execution_id: 'exec-1', runner_id: 'runner-1' },
          agent_reasoning: null,
          summary: 'Allow this flow to run on Work laptop?',
          rule_context: {
            runner_flow: {
              runner: { name: 'Work laptop' },
              harness: 'Codex CLI',
              scope: 'this_run',
            },
          },
          status: 'pending',
          requested_at: new Date(Date.now() - 60_000).toISOString(),
          expires_at: new Date(Date.now() + 60 * 60_000).toISOString(),
          history: [],
        },
      });
      const root = element.shadowRoot!;
      expect((element as any).publicOnly).to.equal(true);
      expect(root.querySelector('h1')!.textContent).to.contain(
        'Runner approval'
      );
      expect(root.querySelector('runner-flow-approval-context')).to.exist;
      expect(root.querySelector('details.runner-flow-ids')).not.to.exist;
      const link = root.querySelector('a[href="/console/approval/req-1"]')!;
      expect(link.textContent).to.contain('View consent in the console');
      expect(link.getAttribute('referrerpolicy')).to.equal('no-referrer');
      expect(root.textContent).to.include('Owner consent can’t be used');
      expect(root.querySelector('[href*="from_approval"]')).not.to.exist;
    });

    for (const [ran, words] of [
      [false, 'Not answered in Preloop'],
      [true, 'Allowed in the terminal'],
    ] as const) {
      it(`says "${words}" on the public token page`, async () => {
        const element = await mountWithToken({
          getStatus: 401,
          publicData: {
            id: 'req-1',
            tool_name: 'Write',
            tool_args: {},
            agent_reasoning: null,
            rule_context: {
              asked_locally_on_expiry: true,
              ...(ran && {
                local_run: { at: '2026-06-01T11:01:00Z', status: 'executed' },
              }),
            },
            status: 'expired',
            requested_at: '2026-06-01T10:00:00Z',
            expires_at: '2026-06-01T11:00:00Z',
            resolved_at: '2026-06-01T11:00:00Z',
            history: [],
          },
        });
        expect((element as any).publicOnly).to.equal(true);
        const text = element.shadowRoot!.textContent;
        expect(text).to.contain(words);
        expect(text).to.not.match(/Not answered(?! in Preloop)/);
        expect(text).to.not.contain('no response within the window');
      });
    }

    // Issue #335: an escalation recipient holding a valid link sees the
    // request whatever went wrong with the signed-in read.
    for (const status of [401, 500, 502]) {
      it(`loads the public payload after an HTTP ${status}`, async () => {
        const element = await mountWithToken({ getStatus: status });

        expect(publicReads()).to.have.length(1);
        expect((element as any).publicOnly).to.be.true;
        expect((element as any).loadFailure).to.equal(null);
        expect(element.shadowRoot?.textContent).to.not.contain(
          "Couldn't load this approval request"
        );
      });
    }

    it('loads the public payload when the account read throws', async () => {
      const element = await mountWithToken({ getThrows: true });

      expect(publicReads()).to.have.length(1);
      expect((element as any).publicOnly).to.be.true;
      expect((element as any).loadFailure).to.equal(null);
    });

    it('still reports the server error when the token read fails too', async () => {
      const element = await mountWithToken({
        getStatus: 500,
        publicData: null,
      });

      expect(publicReads()).to.have.length(1);
      expect((element as any).loadFailure?.kind).to.equal('error');
      expect(element.shadowRoot?.textContent).to.contain(
        "Couldn't load this approval request"
      );
    });
  });

  it('submits public decisions through the token endpoint', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/approval/req-1?token=tok-123'
    );
    fetchStub = createFetchStub({
      request: null,
      publicData: {
        id: 'req-1',
        tool_name: 'shell_command',
        tool_args: { command: 'ls -la' },
        agent_reasoning: null,
        status: 'pending',
        requested_at: '2026-06-01T10:00:00Z',
        expires_at: '2026-06-01T11:00:00Z',
        resolved_at: null,
        history: [],
      },
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    (element as any).comment = 'approved from the link';
    await (element as any).handleApprove();
    await element.updateComplete;

    const decideCall = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).includes('/decide'));
    expect(decideCall, 'expected a POST to the token decide endpoint').to.exist;
    const body = JSON.parse(String((decideCall!.args[1] as RequestInit).body));
    expect(body.action).to.equal('approve');
    expect(body.comment).to.equal('approved from the link');
    window.history.replaceState({}, '', '/');
  });

  it('keeps workflow history after a token-path decision with empty history', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/approval/req-1?token=tok-123'
    );
    const publicHistory = [
      {
        event_type: 'approval_requested',
        detail: "Approval requested for tool 'shell_command'",
        comment: null,
        timestamp: '2026-06-01T10:00:00Z',
      },
      {
        event_type: 'notification_sent',
        detail: 'Notification via email to 1 recipient (sent)',
        comment: null,
        timestamp: '2026-06-01T10:00:01Z',
      },
    ];
    fetchStub = createFetchStub({
      request: null,
      publicData: {
        id: 'req-1',
        tool_name: 'shell_command',
        tool_args: { command: 'ls -la' },
        agent_reasoning: null,
        status: 'pending',
        requested_at: '2026-06-01T10:00:00Z',
        expires_at: '2026-06-01T11:00:00Z',
        resolved_at: null,
        history: publicHistory,
      },
      decideHistory: [],
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await waitUntil(
      () => (element as any).history?.length === 2,
      'history did not load'
    );
    await element.updateComplete;

    expect(element.shadowRoot?.textContent).to.contain('Route history');
    await (element as any).handleApprove();
    await element.updateComplete;

    expect((element as any).history.length).to.equal(2);
    expect(element.shadowRoot?.textContent).to.contain('Route history');
    expect(element.shadowRoot?.textContent).to.contain(
      "Approval requested for tool 'shell_command'"
    );
    window.history.replaceState({}, '', '/');
  });

  it('replaces workflow history when the decide payload includes events', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/approval/req-1?token=tok-123'
    );
    fetchStub = createFetchStub({
      request: null,
      publicData: {
        id: 'req-1',
        tool_name: 'shell_command',
        tool_args: { command: 'ls -la' },
        agent_reasoning: null,
        status: 'pending',
        requested_at: '2026-06-01T10:00:00Z',
        expires_at: '2026-06-01T11:00:00Z',
        resolved_at: null,
        history: [
          {
            event_type: 'approval_requested',
            detail: "Approval requested for tool 'shell_command'",
            comment: null,
            timestamp: '2026-06-01T10:00:00Z',
          },
        ],
      },
      decideHistory: [
        {
          event_type: 'approval_requested',
          detail: "Approval requested for tool 'shell_command'",
          comment: null,
          timestamp: '2026-06-01T10:00:00Z',
        },
        {
          event_type: 'vote_received',
          detail: 'Approval vote received (token-based) via token link',
          comment: null,
          timestamp: '2026-06-01T10:30:00Z',
        },
      ],
    });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await (element as any).handleApprove();
    await element.updateComplete;

    expect((element as any).history.length).to.equal(2);
    expect(element.shadowRoot?.textContent).to.contain(
      'Approval vote received'
    );
    window.history.replaceState({}, '', '/');
  });

  it('shows a not-found warning when the request is missing', async () => {
    fetchStub = createFetchStub({ request: null });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    expect(element.shadowRoot?.textContent).to.contain('not found');
  });

  it('renders an error alert when loading fails', async () => {
    fetchStub = createFetchStub({ getFails: true });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');
    await element.updateComplete;

    const alert = element.shadowRoot?.querySelector('sl-alert');
    expect(alert).to.exist;
    expect(alert?.getAttribute('variant')).to.equal('danger');
    expect(alert?.textContent).to.contain(
      "Couldn't load this approval request"
    );
  });

  describe('when the request cannot be shown', () => {
    function stubStatus(status: number) {
      return sinon
        .stub(window, 'fetch')
        .callsFake(async () =>
          json(
            status === 403
              ? { detail: 'Permission denied. Required: view_approvals' }
              : { detail: 'Approval request not found' },
            status
          )
        );
    }

    async function mount() {
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      await waitUntil(() => !(element as any).loading, 'still loading');
      await element.updateComplete;
      return element;
    }

    function actionLabels(element: ApprovalView) {
      return Array.from(
        element.shadowRoot?.querySelectorAll(
          '.load-failure-actions sl-button'
        ) ?? []
      ).map((button) => button.textContent?.trim());
    }

    it('offers a way back and a retry when the request is not found', async () => {
      fetchStub = stubStatus(404);
      const element = await mount();

      const text = element.shadowRoot?.textContent ?? '';
      expect(text).to.contain('Approval request not found');
      expect(text).to.contain('a different account');
      expect(actionLabels(element)).to.deep.equal([
        'Back to approvals',
        'Retry',
      ]);
      const back = element.shadowRoot?.querySelector(
        '.load-failure-actions sl-button[href]'
      );
      expect(back?.getAttribute('href')).to.equal('/console/approvals');
    });

    it('blames access, not the request, on a 403', async () => {
      fetchStub = stubStatus(403);
      const element = await mount();

      const text = element.shadowRoot?.textContent ?? '';
      expect(text).to.contain("You can't see this request");
      expect(text).to.not.contain('Approval request not found');
      expect(actionLabels(element)).to.deep.equal([
        'Back to approvals',
        'Retry',
      ]);
    });

    it('loads again on Retry', async () => {
      fetchStub = createFetchStub({ getFails: true });
      const element = await mount();
      fetchStub.restore();
      fetchStub = createFetchStub();

      const retry = Array.from(
        element.shadowRoot?.querySelectorAll(
          '.load-failure-actions sl-button'
        ) ?? []
      ).find((button) => button.textContent?.trim() === 'Retry') as HTMLElement;
      retry.click();
      await waitUntil(
        () => !!(element as any).approvalRequest,
        'Retry did not load the request'
      );
    });
  });

  it('approves a pending request', async () => {
    fetchStub = createFetchStub({ request: pendingRequest() });
    const element = (await fixture(
      html`<approval-view .requestId=${'req-1'}></approval-view>`
    )) as ApprovalView;

    await waitUntil(() => !(element as any).loading, 'still loading');

    (element as any).comment = 'approved by test';
    await (element as any).handleApprove();
    await element.updateComplete;

    expect((element as any).approvalRequest?.status).to.equal('approved');
    expect((element as any).decisionTaken).to.be.true;
    const approveCall = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).includes('/approve'));
    expect(approveCall, 'expected a POST to /approve').to.exist;
  });

  describe('agent questions', () => {
    async function renderQuestion(overrides: Record<string, unknown> = {}) {
      fetchStub = createFetchStub({ request: questionRequest(overrides) });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;

      await waitUntil(() => !(element as any).loading, 'still loading');
      await element.updateComplete;

      const panel = element.shadowRoot?.querySelector(
        'question-answer-panel'
      ) as any;
      expect(panel, 'expected a question-answer-panel').to.exist;
      await panel.updateComplete;
      return { element, panel };
    }

    function bodyOf(call: sinon.SinonSpyCall) {
      return JSON.parse(String((call.args[1] as RequestInit).body));
    }

    it('renders option buttons and the answer field for a question', async () => {
      const { element, panel } = await renderQuestion();

      expect(element.shadowRoot?.textContent).to.contain('Agent question');
      expect(panel.shadowRoot.textContent).to.contain('Which colour?');

      const options = panel.shadowRoot.querySelectorAll('.question-option');
      expect(options.length).to.equal(2);
      expect(options[0].textContent.trim()).to.equal('blue');
      expect(options[1].textContent.trim()).to.equal('green');
      expect(panel.shadowRoot.querySelector('.answer-input')).to.exist;

      // The decision bar is hidden for questions: the panel carries them.
      expect(element.shadowRoot?.querySelector('.decision-bar')).to.not.exist;
    });

    it('ignores the decision keys on a question', async () => {
      // Same registry rule as the hidden decision bar: a question is
      // answered in its panel, so there is no Approve to reach for.
      await renderQuestion();

      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' }));
      await aTimeout(0);
      expect(decisionCall('approve'), 'a key approved a question').to.be
        .undefined;
    });

    it('submits selected_option when an option is clicked', async () => {
      const { element, panel } = await renderQuestion();

      const options = panel.shadowRoot.querySelectorAll('.question-option');
      options[1].click();
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .some((c) => String(c.args[0]).includes('/approve')),
        'no approve call'
      );
      await element.updateComplete;

      const approveCall = fetchStub
        .getCalls()
        .find((c) => String(c.args[0]).includes('/approve'))!;
      const body = bodyOf(approveCall);
      expect(body.approved).to.be.true;
      expect(body.selected_option).to.equal('green');
      expect(body.answer_text).to.be.undefined;
    });

    it('submits answer_text when free text is sent', async () => {
      const { element, panel } = await renderQuestion();

      const textarea = panel.shadowRoot.querySelector('.answer-input') as any;
      textarea.value = 'teal';
      textarea.dispatchEvent(
        new CustomEvent('sl-input', { bubbles: true, composed: true })
      );
      await panel.updateComplete;

      const send = panel.shadowRoot.querySelector(
        '.send-answer'
      ) as HTMLElement;
      send.click();
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .some((c) => String(c.args[0]).includes('/approve')),
        'no approve call'
      );
      await element.updateComplete;

      const body = bodyOf(
        fetchStub
          .getCalls()
          .find((c) => String(c.args[0]).includes('/approve'))!
      );
      expect(body.approved).to.be.true;
      expect(body.answer_text).to.equal('teal');
      expect(body.selected_option).to.be.undefined;
    });

    it('hides the answer field when free text is not allowed', async () => {
      const { panel } = await renderQuestion({ allow_free_text: false });

      expect(panel.shadowRoot.querySelector('.answer-input')).to.not.exist;
      expect(
        panel.shadowRoot.querySelectorAll('.question-option').length
      ).to.equal(2);
    });

    it('declines the request when the question is dismissed', async () => {
      const { element, panel } = await renderQuestion();

      const dismiss = panel.shadowRoot.querySelector(
        '.dismiss-question'
      ) as HTMLElement;
      dismiss.click();
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .some((c) => String(c.args[0]).includes('/decline')),
        'no decline call'
      );
      await element.updateComplete;

      const body = bodyOf(
        fetchStub
          .getCalls()
          .find((c) => String(c.args[0]).includes('/decline'))!
      );
      expect(body.approved).to.be.false;
      await waitUntil(
        () => (element as any).approvalRequest?.status === 'declined',
        'request was not marked declined'
      );
    });

    it('renders a form instead of a textarea when the agent sent a schema', async () => {
      const { element, panel } = await renderQuestion({
        question: 'Which findings do you waive?',
        allow_free_text: true,
        question_items: [
          { id: 'CVE-1', title: 'curl 8.4.0', severity: 'high' },
          { id: 'CVE-2', title: 'requests 2.31.0', severity: 'medium' },
        ],
        question_schema: WAIVER_SCHEMA,
        has_answer_form: true,
      });

      const form = panel.shadowRoot.querySelector('answer-form');
      expect(form, 'expected an answer form').to.exist;
      await form.updateComplete;
      // The rows are read, not matched against ids in prose.
      expect(form.shadowRoot.textContent).to.contain('curl 8.4.0');
      expect(
        form.shadowRoot.querySelectorAll('.item-checkbox').length
      ).to.equal(2);
      // The option buttons are gone: they would answer a different question.
      expect(
        panel.shadowRoot.querySelectorAll('.question-option').length
      ).to.equal(0);
      void element;
    });

    it('posts the form as answer JSON, with the author left to the server', async () => {
      const { element, panel } = await renderQuestion({
        question: 'Which findings do you waive?',
        question_items: [{ id: 'CVE-1', title: 'curl 8.4.0' }],
        question_schema: WAIVER_SCHEMA,
        has_answer_form: true,
      });

      const form = panel.shadowRoot.querySelector('answer-form') as any;
      await form.updateComplete;
      const box = form.shadowRoot.querySelector('.item-checkbox');
      box.checked = true;
      box.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
      await form.updateComplete;
      const reason = form.shadowRoot.querySelector('.field-input');
      reason.value = 'no fix released yet';
      reason.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
      await form.updateComplete;

      (panel.shadowRoot.querySelector('.send-form') as HTMLElement).click();
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .some((c) => String(c.args[0]).includes('/approve')),
        'no approve call'
      );
      await element.updateComplete;

      const body = bodyOf(
        fetchStub
          .getCalls()
          .find((c) => String(c.args[0]).includes('/approve'))!
      );
      expect(body.approved).to.be.true;
      expect(body.answer).to.deep.equal({
        waived: [{ id: 'CVE-1', reason: 'no fix released yet' }],
      });
      expect(body.answer.approver, 'the author is never typed').to.be.undefined;
    });

    it('sends nothing while a required field is empty', async () => {
      const { panel } = await renderQuestion({
        question_items: [{ id: 'CVE-1', title: 'curl 8.4.0' }],
        question_schema: WAIVER_SCHEMA,
        has_answer_form: true,
      });

      (panel.shadowRoot.querySelector('.send-form') as HTMLElement).click();
      await aTimeout(10);

      expect(
        fetchStub
          .getCalls()
          .some((c) => String(c.args[0]).includes('/approve')),
        'an empty form was submitted'
      ).to.be.false;
    });

    it('renders the recorded answer of a decided question as fields', async () => {
      fetchStub = createFetchStub({
        request: questionRequest({
          status: 'approved',
          resolved_at: new Date().toISOString(),
          question_schema: WAIVER_SCHEMA,
          structured_answer: {
            waived: [{ id: 'CVE-1', reason: 'no fix released yet' }],
            approver: 'tester@example.com',
          },
        }),
      });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;
      await waitUntil(() => !(element as any).loading, 'still loading');
      await element.updateComplete;

      const recorded = element.shadowRoot?.querySelector('.recorded-answer');
      expect(recorded, 'expected the answer section').to.exist;
      const text = recorded?.textContent || '';
      expect(text).to.contain('Findings to waive');
      expect(text).to.contain('no fix released yet');
      expect(text, 'no raw JSON on screen').to.not.contain('{"');
    });

    it('renders the normal approve/decline UI when question fields are absent', async () => {
      fetchStub = createFetchStub({ request: pendingRequest() });
      const element = (await fixture(
        html`<approval-view .requestId=${'req-1'}></approval-view>`
      )) as ApprovalView;

      await waitUntil(() => !(element as any).loading, 'still loading');
      await element.updateComplete;

      expect(element.shadowRoot?.querySelector('question-answer-panel')).to.not
        .exist;
      expect(element.shadowRoot?.querySelector('.decision-comment')).to.exist;
      expect(
        element.shadowRoot?.querySelectorAll('.decision-bar sl-button').length
      ).to.equal(2);
    });
  });
});
