import { html, fixture, expect, nextFrame, waitUntil } from '@open-wc/testing';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { LOCATION_CHANGED, Router } from '../../router';
import sinon from 'sinon';

import '../../components/view-header.ts';
import './approvals-view';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { answerConfirmDialog } from '../../utils/test-confirm-dialog';
import { bulkActionButton, bulkCountText } from '../../utils/test-bulk-bar';
import type { ApprovalsView } from './approvals-view';
import type SlAlert from '@shoelace-style/shoelace/dist/components/alert/alert.js';

describe('ApprovalsView', () => {
  let fetchStub: sinon.SinonStub;
  /** Per id results the stubbed batch endpoint should return, if any. */
  let batchOutcomes: Record<string, unknown> = {};
  /** Grants the stubbed runner-flow-grants endpoint lists. */
  let flowGrants: unknown[] = [];

  function createFetchStub(approvalRequests: unknown[] = []) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        const json = (data: unknown) =>
          new Response(JSON.stringify(data), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });

        if (url.includes('/approve') && method === 'POST') {
          return json({
            status: 'approved',
            resolved_at: new Date().toISOString(),
          });
        }

        if (url.includes('/decline') && method === 'POST') {
          return json({
            status: 'declined',
            resolved_at: new Date().toISOString(),
          });
        }

        if (url.includes('/decide-batch') && method === 'POST') {
          const ids = JSON.parse(String(init?.body)).ids as string[];
          return json({
            results: ids.map((id) => batchOutcomes[id] ?? { id, ok: true }),
            succeeded: ids.length,
            failed: 0,
          });
        }

        if (url.includes('/api/v1/approval-requests') && method === 'GET') {
          return json(approvalRequests);
        }

        if (url.includes('/api/v1/runner-flow-grants')) {
          if (method === 'DELETE') return json({ id: 'grant-1' });
          return json(flowGrants);
        }

        return json({ detail: `Unhandled: ${method} ${url}` });
      });
  }

  function baseRequest(overrides: Record<string, unknown> = {}) {
    return {
      id: 'ar-1',
      account_id: 'acc-1',
      tool_configuration_id: 'tc-1',
      approval_workflow_id: 'aw-1',
      execution_id: null,
      tool_name: 'example_tool',
      summary: null,
      tool_args: {},
      agent_reasoning: null,
      status: 'pending',
      requested_at: new Date().toISOString(),
      resolved_at: null,
      expires_at: null,
      approver_comment: null,
      ...overrides,
    };
  }

  it('reviews a human rule diff separately and respects cancellation and lost authority', async () => {
    const queue = '/api/v1/policies/proposals';
    fetchStub = createFetchStub();
    fetchStub.withArgs(queue + '?offset=0').callsFake(async () =>
      Response.json([
        {
          id: 'change',
          kind: 'policy_change',
          status: 'pending',
          summary: { added: 0, changed: 1, removed: 0, loosens: false },
          proposer: { user_id: 'member' },
          expires_at: new Date(Date.now() + 3600000).toISOString(),
          checks: { schema: 'passed', examples: [], warnings: [] },
          simulation: { days: 7, compared: 1, changed: 1, sampled: 1 },
          diff: {
            changes: [
              { path: '$.rules', old_value: 'allow', new_value: 'deny' },
            ],
          },
        },
      ])
    );
    fetchStub
      .withArgs(queue + '/change/apply')
      .callsFake(async () =>
        Response.json({ detail: 'Policy management required' }, { status: 403 })
      );
    const el = await fixture<ApprovalsView>(
      html`<approvals-view></approvals-view>`
    );
    const panel = () =>
      el.shadowRoot!.querySelector('policy-proposals')?.shadowRoot;
    const apply = () =>
      panel()?.querySelector<HTMLElement>('sl-button[variant=primary]');
    const writes = () =>
      fetchStub
        .getCalls()
        .filter((c) => (c.args[1]?.method || 'GET') !== 'GET')
        .map((c) => String(c.args[0]));
    await waitUntil(() => !!apply());
    panel()!.querySelector('details')!.open = true;
    expect(panel()!.textContent).to.include('allow');
    expect(panel()!.textContent).to.include('deny');
    apply()!.click();
    await answerConfirmDialog(false);
    await nextFrame();
    expect(writes()).to.eql([]);
    apply()!.click();
    await answerConfirmDialog(true);
    await waitUntil(() =>
      panel()?.textContent?.includes('Policy management required')
    );
    expect(writes()).to.eql([queue + '/change/apply']);
  });

  it('shows intent alongside a summary and opens the argument reader', async () => {
    const element = await renderList([
      baseRequest({
        summary: 'Check files',
        agent_reasoning: 'Verify the export',
        tool_args: { code: 'const x = 1;' },
      }),
    ]);
    expect(element.shadowRoot!.textContent).to.include('Verify the export');
    element
      .shadowRoot!.querySelector<HTMLElement>('summary.arguments')!
      .click();
    await waitUntil(
      () => !!element.shadowRoot!.querySelector('approval-request-content')
    );
  });
  it('shows recovery guidance on the first native delivery warning', async () => {
    const element = await renderList([
      baseRequest({
        tool_args: { _preloop_native_delivery_warning: 'Email only' },
      }),
    ]);
    const banner = element.shadowRoot!.querySelector(
      '[data-testid="native-delivery-warning"]'
    );
    expect(banner).to.exist;
    expect(banner!.textContent).to.contain('preloop agents pause');
    expect(banner!.textContent!.replace(/\s+/g, ' ')).to.contain(
      'Review pending requests'
    );
  });

  it('shows historical delivery warnings when the pending list is empty', async () => {
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const data = String(input).endsWith('/stats')
        ? {
            total: 1,
            pending: 0,
            approved: 0,
            declined: 0,
            expired: 1,
            cancelled: 0,
            human_approved: 0,
            human_declined: 0,
            auto_approved_by_bypass: 0,
            avg_response_minutes: null,
            tools: [],
            has_native_delivery_warning: true,
          }
        : [];
      return new Response(JSON.stringify(data), {
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const element = await fixture<ApprovalsView>(
      html`<approvals-view></approvals-view>`
    );
    await waitUntil(
      () =>
        !!element.shadowRoot!.querySelector(
          '[data-testid="native-delivery-warning"]'
        )
    );
    expect(
      element.shadowRoot!.querySelector(
        '[data-testid="native-delivery-warning"]'
      )
    ).to.exist;
  });

  it('explains outstanding chat failures and links to the connection', async () => {
    fetchStub = sinon.stub(window, 'fetch').callsFake(
      async (url) =>
        new Response(
          JSON.stringify(
            String(url).endsWith('/stats')
              ? {
                  total: 3,
                  tools: [],
                  chat_delivery_failures: [
                    {
                      provider: 'slack',
                      count: 3,
                      since: '2026-01-02T07:05:00Z',
                      reason: 'Invalid request or provider refused operation',
                    },
                  ],
                }
              : []
          )
        )
    );
    const el = await fixture<ApprovalsView>(
      html`<approvals-view></approvals-view>`
    );
    const banner = () =>
      el.shadowRoot!.querySelector('[data-testid="chat-delivery-failures"]');
    await waitUntil(() => Boolean(banner()));
    expect(banner()!.textContent!.replace(/\s+/g, ' ')).to.contain(
      '3 approvals could not be delivered to Slack'
    );
    expect(banner()!.textContent).to.contain(
      'Check the destination and send a test approval.'
    );
    expect(banner()!.querySelector('a')?.getAttribute('href')).to.equal(
      '/console/settings/chat'
    );
  });

  it('shows final outcomes and my earlier vote in Decided without a waiting row', async () => {
    history.replaceState(null, '', '?status=decided');
    const el = await renderList([
      baseRequest({ id: 'waiting' }),
      baseRequest({ id: 'mine', my_decision: 'declined' }),
      ...['approved', 'declined', 'expired', 'cancelled'].map((status) =>
        baseRequest({ id: status, status })
      ),
    ]);
    const rows = [
      ...el.shadowRoot!.querySelectorAll<HTMLElement>('.approval-item'),
    ];
    expect(rows.map((row) => row.dataset.requestId)).to.have.members([
      'mine',
      'approved',
      'declined',
      'expired',
      'cancelled',
    ]);
    expect(el.shadowRoot!.querySelector('[data-selection-id]')).to.be.null;
  });

  it('distinguishes expired chat delivery outcomes and leaves unknown history neutral', async () => {
    window.history.replaceState(null, '', '?status=expired');
    const el = await renderList([
      baseRequest({
        id: 'failed',
        status: 'expired',
        chat_delivery_status: 'failed',
      }),
      baseRequest({
        id: 'sent',
        status: 'expired',
        chat_delivery_status: 'sent',
      }),
      baseRequest({ id: 'unknown', status: 'expired' }),
      baseRequest({
        id: 'late',
        status: 'expired',
        chat_delivery_status: 'late',
      }),
    ]);
    const row = (id: string) =>
      el.shadowRoot!.querySelector(`[data-request-id="${id}"]`)!.textContent!;
    expect(row('failed')).to.include('Chat delivery failed');
    expect(row('sent')).to.include('Delivered to chat');
    expect(row('unknown')).not.to.include('Chat delivery failed');
    expect(row('unknown')).not.to.include('Delivered to chat');
    expect(row('late')).to.include('Expired before chat delivery');
  });

  it('does not show a delivery warning for ordinary approvals', async () => {
    const element = await renderList([baseRequest()]);
    expect(
      element.shadowRoot!.querySelector(
        '[data-testid="native-delivery-warning"]'
      )
    ).not.to.exist;
  });

  function questionRequest(overrides: Record<string, unknown> = {}) {
    return baseRequest({
      tool_name: 'ask_user',
      summary: 'Which colour?',
      is_question: true,
      question: 'Which colour?',
      question_options: ['blue', 'green'],
      allow_free_text: true,
      ...overrides,
    });
  }

  async function renderList(requests: unknown[]) {
    fetchStub = createFetchStub(requests);
    const element = (await fixture(
      html`<approvals-view></approvals-view>`
    )) as ApprovalsView;

    await waitUntil(
      () => !(element as any).loading,
      'Approvals view did not finish loading'
    );
    await element.updateComplete;
    return element;
  }

  it('leaves rule availability to the case in the new console', async () => {
    setNewConsoleForTest(true);
    try {
      const view = await renderList([
        baseRequest({ id: 'route', rule_context: { source: 'registry' } }),
        baseRequest({
          id: 'scoped',
          rule_context: { source: 'subject_scoped_rule' },
        }),
        baseRequest({ id: 'ordinary' }),
      ]);
      const root = view.shadowRoot!;
      expect(root.textContent).not.to.include('Create the rule in Tools');
      expect(root.textContent).not.to.include('Edit the existing agent');
      expect(root.querySelector('[href*="from_approval"]')).not.to.exist;
      for (const id of ['route', 'scoped', 'ordinary']) {
        const link = root.querySelector(
          `.approval-tool a[href="/console/approvals/${id}"]`
        );
        expect(link?.textContent?.trim()).to.equal('View rule options');
      }
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('starts rule drafts from the Classic list with unchecked arguments', async () => {
    const element = await renderList([
      baseRequest({ id: 'example-call', tool_args: { project: 'example' } }),
    ]);
    const link = element.shadowRoot!.querySelector(
      'a[href*="from_approval=example-call"]'
    );
    expect(link?.getAttribute('href')).to.equal(
      '/console/rule-editor?from_approval=example-call&select_arguments=none'
    );
  });

  it('explains unavailable rule drafts in the list without prompting on questions', async () => {
    const view = await renderList([
      baseRequest({
        id: 'hidden',
        tool_args: { nested: ['value [REDACTED:email]'] },
      }),
      baseRequest({ id: 'question', is_question: true, tool_args: {} }),
    ]);
    const row = (id: string) =>
      view.shadowRoot!.querySelector(`[data-request-id="${id}"]`)!;
    expect(row('hidden').textContent).to.include(
      'Call arguments were redacted'
    );
    expect(row('question').textContent).not.to.include('rule');
    expect(view.shadowRoot!.querySelector('[href*="from_approval"]')).not.to
      .exist;
  });

  it('refreshes missed requests without a socket event and stops on disconnect', async () => {
    const clock = sinon.useFakeTimers({
      toFake: ['setInterval', 'clearInterval'],
    });
    try {
      const requests: unknown[] = [];
      const element = await renderList(requests);
      requests.push(baseRequest({ id: 'missed' }));
      await clock.tickAsync(15000);
      await waitUntil(() =>
        (element as any).approvalRequests.some(
          (row: { id: string }) => row.id === 'missed'
        )
      );
      element.remove();
      const calls = fetchStub.callCount;
      await clock.tickAsync(30000);
      expect(fetchStub.callCount).to.equal(calls);
    } finally {
      clock.restore();
    }
  });

  it('lists always-allowed runner flows and revokes one', async () => {
    flowGrants = [
      {
        id: 'grant-1',
        runner_id: 'runner-1',
        runner_name: 'Work laptop',
        flow_id: 'flow-1',
        flow_name: 'Nightly review',
        created_at: '2026-06-01T10:00:00Z',
      },
    ];
    try {
      const element = await renderList([]);
      await waitUntil(
        () => !!element.shadowRoot!.querySelector('section.flow-grants'),
        'grants not rendered'
      );
      const section = element.shadowRoot!.querySelector('section.flow-grants')!;
      expect(section.textContent).to.contain('Nightly review');
      expect(section.textContent).to.contain('Work laptop');
      (section.querySelector('.revoke-flow-grant') as HTMLElement).click();
      await waitUntil(
        () => !element.shadowRoot!.querySelector('section.flow-grants'),
        'grant not removed'
      );
      expect(
        fetchStub
          .getCalls()
          .some(
            (c) =>
              String(c.args[0]).includes('/runner-flow-grants/grant-1') &&
              (c.args[1] as RequestInit)?.method === 'DELETE'
          )
      ).to.equal(true);
    } finally {
      flowGrants = [];
    }
  });

  it('labels decisions from recorded causes without inferring a person', async () => {
    const requests = [
      { auto_approved_reason: 'native_tool_approvals_off' },
      { auto_approved_reason: 'bypass' },
      { auto_approved_reason: 'flow_approval_policy' },
      { decided_by_ai: true },
      { human_decision_recorded: true },
      { decided_by_human: true },
      { auto_approved_reason: 'future_reason' },
    ].map((cause, i) =>
      baseRequest({
        id: `cause-${i}`,
        status: 'approved',
        requested_at: '2026-01-01T00:00:00Z',
        auto_approval_bypass_id: null,
        ...cause,
      })
    );
    const element = await renderList(requests);
    (element as any).statusFilter = 'all';
    (element as any).applyFilters();
    await element.updateComplete;
    const labels = Array.from(
      element.shadowRoot!.querySelectorAll('[data-decision-cause]')
    ).map((el) => el.textContent!.trim());
    expect(labels).to.deep.equal([
      'Native approvals off',
      'Time-boxed bypass',
      'Rule',
      'AI decision',
      'Person',
      'Decision source unknown',
      'Automatic decision',
    ]);
  });

  function bodyOf(call: sinon.SinonSpyCall) {
    return JSON.parse(String((call.args[1] as RequestInit).body));
  }

  it('shows the recorded person cause immediately after a local approval', async () => {
    const request = baseRequest();
    const element = await renderList([request]);
    fetchStub.callsFake(
      async () =>
        new Response(
          JSON.stringify({
            ...request,
            status: 'approved',
            human_decision_recorded: true,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
    );
    await (element as any).handleRowApprove(request);
    (element as any).statusFilter = 'all';
    (element as any).applyFilters();
    await element.updateComplete;
    expect(
      element
        .shadowRoot!.querySelector('[data-decision-cause]')
        ?.textContent?.trim()
    ).to.equal('Person');
  });

  for (const [cause, label] of [
    [{ human_decision_recorded: true }, 'Person'],
    [{ decided_by_ai: true }, 'AI decision'],
    [{ auto_approved_reason: 'bypass' }, 'Time-boxed bypass'],
  ] as const) {
    it(`refreshes ${label} evidence after a websocket decision`, async () => {
      const request = baseRequest();
      const element = await renderList([request]);
      fetchStub.resetHistory();
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = new URL(String(input), window.location.origin);
        return new Response(
          JSON.stringify(
            url.pathname.endsWith('/approval-requests')
              ? url.searchParams.get('status') === 'pending'
                ? []
                : [{ ...request, ...cause, status: 'approved' }]
              : {}
          ),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      });
      (element as any).statusFilter = 'all';
      for (let i = 0; i < 3; i++) {
        (element as any).handleWebSocketMessage({
          type: 'approval_approved',
          approval_request_id: request.id,
        });
      }
      await waitUntil(
        () =>
          element
            .shadowRoot!.querySelector('[data-decision-cause]')
            ?.textContent?.trim() === label
      );
      const reads = fetchStub
        .getCalls()
        .map((call) => new URL(String(call.args[0]), window.location.origin));
      expect(
        reads.filter((url) => url.pathname.endsWith('/approval-requests'))
          .length
      ).to.equal(2);
      expect(
        reads.some((url) =>
          url.pathname.endsWith(`/approval-requests/${request.id}`)
        )
      ).to.equal(false);
    });
  }

  beforeEach(() => {
    batchOutcomes = {};
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
  });

  it('refreshes a bulk decision with bounded list reads and no detail reads', async () => {
    const requests = Array.from({ length: 5 }, (_, i) =>
      baseRequest({ id: `bulk-cause-${i}` })
    );
    const element = await renderList(requests);
    (element as any).statusFilter = 'all';
    fetchStub.resetHistory();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), window.location.origin);
      const data = url.pathname.endsWith('/decide-batch')
        ? {
            results: requests.map((row) => ({
              id: row.id,
              ok: true,
              status: 'approved',
            })),
          }
        : url.pathname.endsWith('/approval-requests')
          ? url.searchParams.get('status') === 'pending'
            ? []
            : requests.map((row) => ({
                ...row,
                status: 'approved',
                human_decision_recorded: true,
              }))
          : {};
      return new Response(JSON.stringify(data), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    await (element as any).sendBatchDecision(requests, true);
    await waitUntil(() => {
      const labels = Array.from(
        element.shadowRoot!.querySelectorAll('[data-decision-cause]')
      );
      return (
        labels.length === 5 &&
        labels.every((label) => label.textContent!.trim() === 'Person')
      );
    });
    const paths = fetchStub
      .getCalls()
      .map(
        (call) => new URL(String(call.args[0]), window.location.origin).pathname
      );
    expect(
      paths.filter((path) => path.endsWith('/approval-requests')).length
    ).to.equal(2);
    expect(
      paths.some((path) =>
        requests.some((row) => path.endsWith(`/approval-requests/${row.id}`))
      )
    ).to.equal(false);
  });

  afterEach(async () => {
    fetchStub?.restore();
    resetConfirmDialogForTests();
    // toast() schedules show() on the next frame and removes itself on
    // sl-after-hide. Finish that lifecycle before removing any leftovers;
    // direct removal races Shoelace's own toastStack.removeChild listener.
    await nextFrame();
    await Promise.all(
      [...document.querySelectorAll<SlAlert>('sl-alert')].map(async (alert) => {
        await alert.updateComplete;
        await alert.hide();
        alert.remove();
      })
    );
    localStorage.clear();
    window.history.replaceState(null, '', window.location.pathname);
  });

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

  function inMinutes(minutes: number) {
    return new Date(Date.now() + minutes * 60_000).toISOString();
  }

  describe('waiting for you', () => {
    it('puts the waiting group before history and sorts it by expiry', async () => {
      window.history.replaceState(null, '', '?status=all');
      const element = await renderList([
        baseRequest({ id: 'later', expires_at: inMinutes(40) }),
        baseRequest({
          id: 'done',
          status: 'approved',
          resolved_at: new Date().toISOString(),
        }),
        baseRequest({ id: 'soonest', expires_at: inMinutes(3) }),
      ]);

      const headings = Array.from(
        element.shadowRoot?.querySelectorAll('.group-header h2') ?? []
      ).map((h) => h.textContent?.trim());
      expect(headings).to.deep.equal(['Waiting for you', 'History']);

      expect(
        (element as any).waitingRequests.map((r: any) => r.id)
      ).to.deep.equal(['soonest', 'later']);
      expect(
        (element as any).historyRequests.map((r: any) => r.id)
      ).to.deep.equal(['done']);
    });

    it('shows no countdown on a row whose agent stopped waiting (#2818)', async () => {
      const notice =
        'The agent stopped waiting, so this call will not run. Approving or ' +
        'denying only records your decision; if the agent tries the call ' +
        'again, it asks for a new approval.';
      const element = await renderList([
        baseRequest({
          id: 'stopped',
          expires_at: inMinutes(50),
          execution_notice: notice,
          rule_context: {
            source: 'tool_default_workflow',
            decision: 'require_approval',
            rule_name: 'Example rule',
            caller_stopped_at: new Date().toISOString(),
          },
        } as any),
        baseRequest({ id: 'live', expires_at: inMinutes(40) }),
      ]);
      const row = (id: string) =>
        element.shadowRoot!.querySelector(`[data-request-id="${id}"]`)!;
      expect(row('stopped').textContent).to.contain(
        'only records your decision'
      );
      expect(row('stopped').textContent).not.to.contain('expires');
      expect(row('stopped').textContent).to.contain('Agent no longer waiting');
      expect(row('live').textContent).to.contain('Pending');
      expect(row('live').textContent).to.contain('expires');
    });

    it('approves from the row without leaving the list', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);

      const approve = element.shadowRoot?.querySelector(
        '.row-approve'
      ) as HTMLElement;
      expect(approve, 'expected a row-level Approve').to.exist;
      approve.click();

      await waitUntil(() => !!decisionCall('approve'), 'no approve call');
      const body = JSON.parse(
        String((decisionCall('approve')!.args[1] as RequestInit).body)
      );
      expect(body.approved).to.be.true;
      await waitUntil(
        () => (element as any).approvalRequests[0].status === 'approved',
        'row was not marked approved'
      );
    });

    it('confirms before it denies from the row', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);

      const deny = element.shadowRoot?.querySelector(
        '.row-deny'
      ) as HTMLElement;
      expect(deny, 'expected a row-level Deny').to.exist;
      expect(deny.getAttribute('variant')).to.equal('danger');
      expect(deny.hasAttribute('outline'), 'Deny must be outline').to.be.true;
      deny.click();

      await waitUntil(
        () => !!document.querySelector('confirm-dialog'),
        'no confirm dialog'
      );
      expect(decisionCall('decline'), 'denied without confirming').to.be
        .undefined;

      const dialog = document.querySelector('confirm-dialog') as HTMLElement;
      // One denial can be one vote of several, and the list cannot tell.
      expect(dialog.shadowRoot!.textContent).to.contain(
        'unless this request needs several approvals'
      );
      (
        dialog.shadowRoot?.querySelector(
          '[data-testid="confirm-dialog-confirm"]'
        ) as HTMLElement
      ).click();

      await waitUntil(() => !!decisionCall('decline'), 'no decline call');
      await waitUntil(
        () => (element as any).approvalRequests[0].status === 'declined',
        'row was not marked denied'
      );
    });

    it('keeps an expired pending request in history with no decision', async () => {
      const element = await renderList([
        baseRequest({
          id: 'stale',
          requested_at: '2026-07-13T14:59:10Z',
          expires_at: '2026-07-13T15:04:10Z',
        }),
      ]);

      expect((element as any).waitingRequests.length).to.equal(0);
      expect(element.shadowRoot?.querySelector('.row-approve')).to.not.exist;
      expect(element.shadowRoot?.textContent).to.contain('Not answered');
    });

    it('moves a pending row to history when it expires while the list is open', async () => {
      window.history.replaceState(null, '', '?status=all');
      const element = await renderList([
        baseRequest({
          id: 'about-to-expire',
          expires_at: new Date(Date.now() + 400).toISOString(),
        }),
      ]);

      expect(
        (element as any).waitingRequests.map((r: { id: string }) => r.id)
      ).to.deep.equal(['about-to-expire']);
      expect(element.shadowRoot?.querySelector('.row-approve')).to.exist;

      await waitUntil(
        () => (element as any).waitingRequests.length === 0,
        'expired row stayed in Waiting for you',
        { timeout: 3500 }
      );
      await element.updateComplete;

      expect(element.shadowRoot?.querySelector('.row-approve')).to.not.exist;
      expect(element.shadowRoot?.textContent).to.contain('Not answered');
      expect(
        (element as any).historyRequests.map((r: { id: string }) => r.id)
      ).to.deep.equal(['about-to-expire']);
    });

    it('does not post approve once the row has timed out', async () => {
      const element = await renderList([
        baseRequest({
          id: 'ar-1',
          expires_at: new Date(Date.now() + 60_000).toISOString(),
        }),
      ]);
      const request = (element as any).waitingRequests[0];
      request.expires_at = new Date(Date.now() - 1000).toISOString();

      await (element as any).handleRowApprove(request);

      expect(decisionCall('approve'), 'approved after expiry').to.be.undefined;
      expect((element as any).waitingRequests.length).to.equal(0);
      expect(element.shadowRoot?.querySelector('.row-approve')).to.not.exist;
    });
  });

  it('renders the approval list view', async () => {
    fetchStub = createFetchStub([]);
    const element = (await fixture(
      html`<approvals-view></approvals-view>`
    )) as ApprovalsView;

    await waitUntil(
      () => !(element as any).loading,
      'Approvals view did not finish loading'
    );
    await element.updateComplete;

    const header = element.shadowRoot?.querySelector('view-header');
    expect(header).to.exist;
    expect(header?.getAttribute('headerText')).to.equal('Approval requests');
  });

  it('shows empty state when no approval requests', async () => {
    fetchStub = createFetchStub([]);
    const element = (await fixture(
      html`<approvals-view></approvals-view>`
    )) as ApprovalsView;

    await waitUntil(
      () => !(element as any).loading,
      'Approvals view did not finish loading'
    );
    await element.updateComplete;

    const emptyState = element.shadowRoot?.querySelector('.empty-state');
    expect(emptyState).to.exist;
    expect(emptyState?.textContent).to.include('No approval requests yet');
  });

  it('says nothing is waiting, not "no requests yet", over a history (B-19)', async () => {
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = new URL(String(input), window.location.origin);
        const json = (data: unknown) =>
          new Response(JSON.stringify(data), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        if (url.pathname.endsWith('/approval-requests/stats')) {
          return json({
            total: 1200,
            pending: 0,
            approved: 1100,
            declined: 50,
            expired: 30,
            cancelled: 20,
            human_approved: 900,
            human_declined: 50,
            auto_approved_by_bypass: 200,
            avg_response_minutes: 3,
            tools: ['example_tool'],
          });
        }
        if (url.pathname.endsWith('/approval-requests')) {
          return json([]);
        }
        return json({});
      });
    const element = (await fixture(
      html`<approvals-view></approvals-view>`
    )) as ApprovalsView;
    await waitUntil(
      () => !(element as any).loading,
      'Approvals view did not finish loading'
    );
    await element.updateComplete;
    const emptyState = element.shadowRoot?.querySelector('.empty-state');
    expect(emptyState?.textContent).to.include(
      'Nothing is waiting for a decision.'
    );
    expect(emptyState?.textContent).to.not.include('No approval requests yet');
    const showAll = emptyState?.querySelector(
      '[data-testid="show-all-approvals"]'
    ) as HTMLElement;
    expect(showAll).to.exist;
    // Bypasses are not a person's decision: the sentence counts the 950
    // human decisions, not the 1150 approved and declined requests.
    const strip = element.shadowRoot!.querySelector('.stat-strip')!;
    expect(strip.textContent!.replace(/\s+/g, ' ')).to.include(
      '900 of 950 decisions by a person approved'
    );
    // Applies in place: the list switches to All without a reload.
    showAll.click();
    await element.updateComplete;
    expect((element as any).statusFilter).to.equal('all');
    expect(new URLSearchParams(window.location.search).get('status')).to.equal(
      'all'
    );
    window.history.replaceState(null, '', window.location.pathname);
  });

  it('shows a danger alert with Retry instead of the empty state when loading fails', async () => {
    let fail = true;
    fetchStub = sinon.stub(window, 'fetch').callsFake(
      async () =>
        new Response(JSON.stringify(fail ? { detail: 'boom' } : []), {
          status: fail ? 500 : 200,
          headers: { 'Content-Type': 'application/json' },
        })
    );
    const element = (await fixture(
      html`<approvals-view></approvals-view>`
    )) as ApprovalsView;
    await waitUntil(() => !(element as any).loading);
    await element.updateComplete;

    const alert = element.shadowRoot?.querySelector(
      'sl-alert[variant="danger"]'
    );
    expect(alert, 'expected a danger alert').to.exist;
    expect(alert?.textContent).to.contain("Couldn't load approval requests");
    expect(element.shadowRoot?.querySelector('.empty-state')).to.not.exist;

    fail = false;
    (alert?.querySelector('sl-button') as HTMLElement).click();
    await waitUntil(
      () =>
        !(element as any).loading &&
        !element.shadowRoot?.querySelector('sl-alert[variant="danger"]'),
      'Retry did not reload'
    );
    await element.updateComplete;
    expect(element.shadowRoot?.querySelector('.empty-state')).to.exist;
  });

  describe('after a failed load', () => {
    async function renderFailedList(serverRows: unknown[]) {
      const state = { fail: true };
      fetchStub = sinon.stub(window, 'fetch').callsFake(
        async () =>
          new Response(
            JSON.stringify(state.fail ? { detail: 'boom' } : serverRows),
            {
              status: state.fail ? 500 : 200,
              headers: { 'Content-Type': 'application/json' },
            }
          )
      );
      const element = (await fixture(
        html`<approvals-view></approvals-view>`
      )) as ApprovalsView;
      await waitUntil(() => !(element as any).loading);
      await element.updateComplete;
      expect((element as any).loadError).to.contain(
        "Couldn't load approval requests"
      );
      return { element, state };
    }

    const loadError = (element: ApprovalsView) =>
      element.shadowRoot?.querySelector('[data-testid="approvals-load-error"]');

    for (const type of ['approval_created', 'approval_approved']) {
      it(`reloads the whole list and clears the error on a live ${type}`, async () => {
        const { element, state } = await renderFailedList([
          baseRequest({ id: 'existing' }),
          baseRequest({ id: 'arrived' }),
        ]);
        expect(loadError(element)).to.exist;
        state.fail = false;

        (element as any).handleWebSocketMessage({
          type,
          approval_request_id: 'arrived',
          tool_name: 'example_tool',
        });

        await waitUntil(
          () => !(element as any).loading && !loadError(element),
          'the live update did not clear the load error'
        );
        await element.updateComplete;
        // The whole list came back, not just the row the message named.
        const ids = (element as any).approvalRequests.map((r: any) => r.id);
        expect(ids).to.have.members(['existing', 'arrived']);
      });
    }

    it('reads the list instead of showing a created event without details', async () => {
      const { element, state } = await renderFailedList([
        baseRequest({ id: 'arrived', tool_args: { path: '/tmp/example' } }),
      ]);
      state.fail = false;
      (element as any).loadError = null;

      (element as any).handleWebSocketMessage({
        type: 'approval_created',
        approval_request_id: 'arrived',
        tool_name: 'example_tool',
        details_omitted: true,
      });

      await waitUntil(() =>
        (element as any).approvalRequests.some(
          (row: { tool_args?: { path?: string } }) =>
            row.tool_args?.path === '/tmp/example'
        )
      );
    });

    it('keeps the error while the reload still fails', async () => {
      const { element } = await renderFailedList([]);

      (element as any).handleWebSocketMessage({
        type: 'approval_created',
        approval_request_id: 'arrived',
        tool_name: 'example_tool',
      });
      await waitUntil(() => !(element as any).loading);
      await element.updateComplete;

      expect(loadError(element)).to.exist;
    });
  });

  it('shows approval list when requests exist', async () => {
    const mockRequests = [
      {
        id: 'ar-1',
        account_id: 'acc-1',
        tool_configuration_id: 'tc-1',
        approval_workflow_id: 'aw-1',
        execution_id: null,
        tool_name: 'example_tool',
        tool_args: {},
        agent_reasoning: null,
        status: 'pending',
        requested_at: new Date().toISOString(),
        resolved_at: null,
        expires_at: null,
        approver_comment: null,
      },
    ];
    fetchStub = createFetchStub(mockRequests);
    const element = (await fixture(
      html`<approvals-view></approvals-view>`
    )) as ApprovalsView;

    await waitUntil(
      () => (element as any).approvalRequests?.length === 1,
      'Approval requests did not load'
    );
    await element.updateComplete;

    const approvalList = element.shadowRoot?.querySelector('.approval-list');
    expect(approvalList).to.exist;
    const approvalItems =
      element.shadowRoot?.querySelectorAll('.approval-item');
    expect(approvalItems?.length).to.equal(1);
  });

  it('stubs fetch for approval-requests API', async () => {
    fetchStub = createFetchStub([]);
    const element = (await fixture(
      html`<approvals-view></approvals-view>`
    )) as ApprovalsView;

    await waitUntil(
      () => !(element as any).loading,
      'Approvals view did not finish loading'
    );

    expect(fetchStub).to.have.been.called;
    const urls = fetchStub.getCalls().map((c) => String(c.args[0]));
    expect(urls.some((u) => u.includes('/api/v1/approval-requests'))).to.be
      .true;
  });

  describe('attribution', () => {
    /** The attribution line renders into its own shadow root. */
    function lineOf(element: ApprovalsView, requestId: string) {
      const row = element.shadowRoot!.querySelector(
        `[data-request-id="${requestId}"] attribution-line`
      )!;
      return {
        text: row.shadowRoot!.textContent!.replace(/\s+/g, ' ').trim(),
        hrefs: Array.from(row.shadowRoot!.querySelectorAll('a')).map((a) =>
          a.getAttribute('href')
        ),
      };
    }

    it('names and links the agent, key, session and run on the row', async () => {
      const element = await renderList([
        baseRequest({
          id: 'attributed',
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
        }),
      ]);

      const { text, hrefs } = lineOf(element, 'attributed');
      expect(text).to.contain('Claude Code (laptop)');
      expect(text).to.contain('claude-code-laptop');
      expect(text).to.contain('feature/attribution');
      expect(text).to.contain('Nightly audit');
      expect(hrefs).to.deep.equal([
        '/console/agents/agent-1',
        '/console/settings/api-keys/key-1',
        '/console/runtime-sessions?sessionId=session-1',
        '/console/flows/executions/exec-1',
      ]);
      // The requester chip stops saying "AI agent" for a named agent.
      const row = element.shadowRoot!.querySelector(
        '[data-request-id="attributed"]'
      )!;
      expect(row.textContent).to.contain('Claude Code (laptop)');
      expect(row.textContent).to.not.contain('AI agent');
    });

    it('shows just the key when the caller is only a key', async () => {
      const element = await renderList([
        baseRequest({
          id: 'key-only',
          api_key: { id: 'k-2', name: 'ci-deploy' },
        }),
      ]);

      const { text, hrefs } = lineOf(element, 'key-only');
      expect(text).to.equal('Key ci-deploy');
      expect(hrefs).to.deep.equal(['/console/settings/api-keys/k-2']);
    });
  });

  describe('keyboard', () => {
    function press(
      element: ApprovalsView,
      key: string,
      options: { shiftKey?: boolean } = {}
    ) {
      // Keys go to the row the keyboard is on, exactly as they do in the
      // browser: J and K put the focus on a row, so that row is the target.
      const focused =
        element.shadowRoot?.querySelector<HTMLElement>(
          '.approval-item[tabindex="0"]'
        ) ?? element;
      focused.dispatchEvent(
        new KeyboardEvent('keydown', {
          key,
          bubbles: true,
          composed: true,
          ...options,
        })
      );
      return element.updateComplete;
    }

    function rows(element: ApprovalsView) {
      return Array.from(
        element.shadowRoot?.querySelectorAll('.approval-item') ?? []
      ) as HTMLElement[];
    }

    it('moves the focused row with j and k', async () => {
      const element = await renderList([
        baseRequest({ id: 'first', expires_at: inMinutes(3) }),
        baseRequest({ id: 'second', expires_at: inMinutes(30) }),
      ]);

      await press(element, 'j');
      expect((element as any).focusedIndex).to.equal(0);
      await press(element, 'j');
      expect((element as any).focusedIndex).to.equal(1);
      expect(rows(element)[1].getAttribute('tabindex')).to.equal('0');

      await press(element, 'k');
      expect((element as any).focusedIndex).to.equal(0);

      // k on the first row stays put rather than wrapping to the bottom.
      await press(element, 'k');
      expect((element as any).focusedIndex).to.equal(0);
    });

    it('announces live arrivals without moving keyboard focus', async () => {
      const element = await renderList([baseRequest({ id: 'first' })]);
      await press(element, 'j');
      const active = element.shadowRoot?.activeElement;
      for (const [id, message] of [
        ['new-one', '1 new approval request.'],
        ['new-two', '2 new approval requests.'],
      ]) {
        (element as any).handleWebSocketMessage({
          type: 'approval_created',
          approval_request_id: id,
          tool_name: 'example_tool',
        });
        await element.updateComplete;
        const status = element.shadowRoot?.querySelector(
          '[data-console-status]'
        );
        expect(status?.getAttribute('role')).to.equal('status');
        expect(status?.getAttribute('aria-live')).to.equal('polite');
        expect(status?.textContent).to.equal(message);
        expect(element.shadowRoot?.activeElement).to.equal(active);
      }
    });

    it('filters a live call by the real name of its tool', async () => {
      const element = await renderList([baseRequest({ id: 'first' })]);
      (element as any).handleWebSocketMessage({
        type: 'approval_created',
        approval_request_id: 'arrived',
        tool_name: 'mcp/ask_user',
        called_name: 'ask_user',
        expires_at: inMinutes(1),
      });
      (element as any).toolFilter = 'ask_user';
      (element as any).applyFilters();
      await element.updateComplete;
      expect(rows(element).map((row) => row.dataset.requestId)).to.deep.equal([
        'arrived',
      ]);
    });

    it('honors the live reason policy without reloading the page', async () => {
      const element = await renderList([]);
      const refresh = sinon.spy(element as any, 'refreshDecisionCausesSoon');
      (element as any).handleWebSocketMessage({
        type: 'approval_created',
        approval_request_id: 'incoming',
        tool_name: 'example_tool',
        require_reason: true,
        expires_at: inMinutes(1),
      });
      await element.updateComplete;
      expect(rows(element)[0].querySelector('.row-approve')).to.equal(null);
      expect(refresh.called).to.equal(false);
    });

    it('refreshes an OAuth label omitted from a shared broadcast', async () => {
      const element = await renderList([]);
      const refresh = sinon.spy(element as any, 'refreshDecisionCausesSoon');
      (element as any).handleWebSocketMessage({
        type: 'approval_created',
        approval_request_id: 'incoming',
        managed_agent_name: 'Example client',
        tool_name: 'example_tool',
        rule_context: { requester_user_id: 'requester' },
        expires_at: inMinutes(1),
      });
      expect(refresh.calledOnce).to.equal(true);
    });

    it('keeps the focus on the same request when a live insert lands above it', async () => {
      const element = await renderList([
        baseRequest({ id: 'first', expires_at: inMinutes(10) }),
        baseRequest({ id: 'second', expires_at: inMinutes(30) }),
      ]);

      await press(element, 'j');
      await press(element, 'j');
      expect(rows(element)[1].dataset.requestId).to.equal('second');

      // A new request that expires sooner sorts to the top of the waiting
      // group, pushing every row below it down by one.
      (element as any).handleWebSocketMessage({
        type: 'approval_created',
        approval_request_id: 'arrived',
        tool_name: 'example_tool',
        expires_at: inMinutes(1),
      });
      await element.updateComplete;
      expect(rows(element)[0].dataset.requestId).to.equal('arrived');

      const focusedRow = element.shadowRoot?.querySelector<HTMLElement>(
        '.approval-item[tabindex="0"]'
      );
      expect(focusedRow?.dataset.requestId).to.equal('second');

      const go = sinon.stub(Router, 'go');
      try {
        await press(element, 'Enter');
        expect(go.calledWith('/console/approval/second')).to.equal(true);
      } finally {
        go.restore();
      }
    });

    it('clears the focus instead of sliding onto a neighbour when the row leaves', async () => {
      const element = await renderList([
        baseRequest({ id: 'first', expires_at: inMinutes(10) }),
        baseRequest({ id: 'second', expires_at: inMinutes(30) }),
      ]);
      await press(element, 'j');
      expect((element as any).focusedId).to.equal('first');

      // The request drops out of the list (deleted, or filtered away).
      (element as any).approvalRequests = (
        element as any
      ).approvalRequests.filter((r: { id: string }) => r.id !== 'first');
      (element as any).applyFilters();
      await element.updateComplete;

      expect((element as any).focusedId).to.equal(null);
      const before = location.href;
      element.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
      );
      await element.updateComplete;
      expect(location.href, 'opened a neighbour').to.equal(before);
    });

    it('holds a deliberate approval for Undo and never arms a programmatic focus', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);
      rows(element)[0].focus();
      for (const key of 'ad') await press(element, key);
      expect(element.shadowRoot!.querySelector('[data-undo]')).to.equal(null);
      expect(document.querySelector('confirm-dialog')).to.equal(null);
      await press(element, 'j');
      await press(element, 'a', { shiftKey: true });
      expect(element.shadowRoot!.querySelector('[data-undo]')).to.equal(null);
      await press(element, 'a');
      const undo =
        element.shadowRoot!.querySelector<HTMLElement>('[data-undo]')!;
      expect(undo).to.exist;
      undo.click();
      await waitUntil(() => !element.shadowRoot!.querySelector('[data-undo]'));
      expect(decisionCall('approve')).to.equal(undefined);
    });

    it('focuses the reason on D, blocks blank required reasons and sends the comment on Enter', async () => {
      const element = await renderList([
        baseRequest({
          id: 'ar-1',
          expires_at: inMinutes(10),
          require_reason: true,
        }),
      ]);
      expect(rows(element)[0].querySelector('.row-approve')).to.equal(null);
      await press(element, 'j');
      await press(element, 'd');
      const root = document.querySelector('confirm-dialog')!.shadowRoot!;
      await waitUntil(() => root.activeElement?.localName === 'textarea');
      const field = root.querySelector('textarea')!;
      const enter = () =>
        field.dispatchEvent(
          new KeyboardEvent('keydown', {
            key: 'Enter',
            bubbles: true,
            composed: true,
          })
        );
      field.value = '  ';
      enter();
      await nextFrame();
      expect(decisionCall('decline')).to.equal(undefined);
      field.value = 'Check the date';
      enter();
      await waitUntil(() => !!decisionCall('decline'));
      expect(
        JSON.parse(
          String((decisionCall('decline')!.args[1] as RequestInit).body)
        ).comment
      ).to.equal('Check the date');
    });

    it('selects the focused row with x and says so to a screen reader', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);

      await press(element, 'j');
      expect(rows(element)[0].getAttribute('aria-selected')).to.equal('false');

      await press(element, 'x');
      expect((element as any).selectedIds).to.deep.equal(['ar-1']);
      expect(rows(element)[0].getAttribute('aria-selected')).to.equal('true');

      await press(element, 'x');
      expect((element as any).selectedIds).to.deep.equal([]);
    });

    it('opens the focused row with Enter', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);
      const go = sinon.stub(Router, 'go');
      try {
        await press(element, 'j');
        await press(element, 'Enter');
        expect(go.calledWith('/console/approval/ar-1')).to.be.true;
      } finally {
        go.restore();
      }
    });

    it('does not open the row when Enter is pressed on Approve', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);
      await press(element, 'j');
      const go = sinon.stub(Router, 'go');
      try {
        const approve = rows(element)[0].querySelector(
          'sl-button'
        ) as HTMLElement;
        approve.dispatchEvent(
          new KeyboardEvent('keydown', {
            key: 'Enter',
            bubbles: true,
            composed: true,
          })
        );
        await element.updateComplete;
        expect(go.called).to.equal(false);
      } finally {
        go.restore();
      }
    });

    it('leaves keys alone while a filter is being typed in', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);

      const search = element.shadowRoot?.querySelector(
        'sl-input'
      ) as HTMLElement;
      search.dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'a',
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;

      expect(decisionCall('approve'), 'typing decided a request').to.be
        .undefined;
    });

    it('offers the key legend on the waiting group', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);

      const legend = element.shadowRoot?.querySelector('.key-legend');
      expect(legend, 'expected a key legend').to.exist;
      expect(legend?.textContent).to.contain('X select');
      expect(legend?.textContent).to.include('A approve or review · D deny');
    });
  });

  describe('the counts strip (B-L3)', () => {
    function resolved(status: string, id: string) {
      const requestedAt = new Date(Date.now() - 10 * 60_000).toISOString();
      return baseRequest({
        id,
        status,
        requested_at: requestedAt,
        resolved_at: new Date(Date.now() - 8 * 60_000).toISOString(),
      });
    }

    it('states the counts on one hairline strip, not in cards', async () => {
      const element = await renderList([
        baseRequest({ id: 'waiting', expires_at: inMinutes(30) }),
        resolved('approved', 'yes'),
        resolved('declined', 'no'),
      ]);

      expect(
        element.shadowRoot?.querySelectorAll('.stat-card').length
      ).to.equal(0);
      const strip = element.shadowRoot?.querySelector(
        '.stat-strip'
      ) as HTMLElement;
      expect(strip).to.exist;
      // The separators are their own spans, spaced by the flex gap, so the
      // text node reading is the facts joined by the middle dot.
      expect((strip.textContent || '').replace(/\s+/g, ' ').trim()).to.equal(
        '3 requests·1 waiting in this view·1 approved·1 denied·0 not answered·1 of 2 decisions by a person approved·avg response 2m'
      );
    });

    it('says "last 100" instead of a total when the page came back full', async () => {
      const requests = Array.from({ length: 100 }, (_unused, index) =>
        resolved('approved', `ar-${index}`)
      );
      const element = await renderList(requests);

      const strip = element.shadowRoot?.querySelector(
        '.stat-strip'
      ) as HTMLElement;
      const text = (strip.textContent || '').replace(/\s+/g, ' ').trim();
      // "Last 100", never a bare "100 requests": the page limit is not a
      // count of everything the account ever asked for.
      expect(text).to.match(/^Last 100 requests·/);
    });
  });

  describe('new since last visit', () => {
    it('dots a waiting request the first time it is seen and not after', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);
      expect(element.shadowRoot?.querySelector('.new-dot'), 'no new dot').to
        .exist;
      fetchStub.restore();

      const second = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);
      expect(second.shadowRoot?.querySelector('.new-dot'), 'dot came back').to
        .not.exist;
    });
  });

  describe('agent questions', () => {
    async function questionPanel(overrides: Record<string, unknown> = {}) {
      const element = await renderList([questionRequest(overrides)]);
      const panel = element.shadowRoot?.querySelector(
        'question-answer-panel'
      ) as any;
      expect(panel, 'expected an inline question-answer-panel').to.exist;
      await panel.updateComplete;
      return { element, panel };
    }

    it('renders options and the answer field inline on the question card', async () => {
      const { element, panel } = await questionPanel();

      expect(element.shadowRoot?.querySelector('.approval-item.question')).to
        .exist;
      expect(panel.shadowRoot.textContent).to.contain('Which colour?');
      const options = panel.shadowRoot.querySelectorAll('.question-option');
      expect(options.length).to.equal(2);
      expect(panel.shadowRoot.querySelector('.answer-input')).to.exist;
    });

    it('approves with selected_option when an option is clicked', async () => {
      const { element, panel } = await questionPanel();

      panel.shadowRoot.querySelectorAll('.question-option')[0].click();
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
      expect(body.selected_option).to.equal('blue');
      await waitUntil(
        () => (element as any).approvalRequests[0].status === 'approved',
        'question was not marked approved'
      );
    });

    it('approves with answer_text when free text is sent', async () => {
      const { element, panel } = await questionPanel();

      const textarea = panel.shadowRoot.querySelector('.answer-input') as any;
      textarea.value = 'teal';
      textarea.dispatchEvent(
        new CustomEvent('sl-input', { bubbles: true, composed: true })
      );
      await panel.updateComplete;
      (panel.shadowRoot.querySelector('.send-answer') as HTMLElement).click();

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
      expect(body.answer_text).to.equal('teal');
      expect(body.selected_option).to.be.undefined;
    });

    it('declines the request when the question is dismissed', async () => {
      const { element, panel } = await questionPanel();

      (
        panel.shadowRoot.querySelector('.dismiss-question') as HTMLElement
      ).click();
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .some((c) => String(c.args[0]).includes('/decline')),
        'no decline call'
      );
      await waitUntil(
        () => (element as any).approvalRequests[0].status === 'declined',
        'question was not marked declined'
      );
    });

    it('drops a dismissed question that stays pending for other approvers, also after reload', async () => {
      // Two approvers, one needed: the server records this user's decline as
      // a vote and the request stays pending for the other approver.
      const server = [questionRequest()] as Record<string, unknown>[];
      fetchStub = sinon
        .stub(window, 'fetch')
        .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          const method = (init?.method || 'GET').toUpperCase();
          const json = (data: unknown) =>
            new Response(JSON.stringify(data), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            });
          if (url.includes('/decline') && method === 'POST') {
            server[0] = { ...server[0], my_decision: 'declined' };
            return json(server[0]);
          }
          return json(server);
        });
      const mount = async () => {
        const view = (await fixture(
          html`<approvals-view></approvals-view>`
        )) as ApprovalsView;
        await waitUntil(() => !(view as any).loading, 'did not load');
        await view.updateComplete;
        return view;
      };

      const element = await mount();
      const panel = element.shadowRoot?.querySelector(
        'question-answer-panel'
      ) as any;
      await panel.updateComplete;
      (
        panel.shadowRoot.querySelector('.dismiss-question') as HTMLElement
      ).click();
      await waitUntil(
        () => !element.shadowRoot?.querySelector('question-answer-panel'),
        'dismissed question is still listed'
      );
      expect(server[0].status).to.equal('pending');

      const reloaded = await mount();
      expect(
        reloaded.shadowRoot?.querySelector('question-answer-panel'),
        'dismissed question came back after reload'
      ).to.not.exist;
    });

    it('keeps an approve vote pending, unresolved and out of the waiting group', async () => {
      window.history.replaceState(null, '', '?status=all');
      const server = [baseRequest()] as Record<string, unknown>[];
      fetchStub = sinon
        .stub(window, 'fetch')
        .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          const method = (init?.method || 'GET').toUpperCase();
          const json = (data: unknown) =>
            new Response(JSON.stringify(data), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            });
          if (url.includes('/approve') && method === 'POST') {
            server[0] = { ...server[0], my_decision: 'approved' };
            return json(server[0]);
          }
          if (url.includes('awaiting_me=true')) {
            return json(server.filter((r) => !r.my_decision));
          }
          return json(server);
        });
      const element = (await fixture(
        html`<approvals-view></approvals-view>`
      )) as ApprovalsView;
      await waitUntil(() => !(element as any).loading, 'did not load');
      expect(
        fetchStub
          .getCalls()
          .some(
            (c) =>
              String(c.args[0]).includes('status=pending') &&
              String(c.args[0]).includes('awaiting_me=true')
          ),
        'pending page is not filtered on the server'
      ).to.be.true;

      await (element as any).handleRowApprove(
        (element as any).approvalRequests[0]
      );
      await element.updateComplete;

      const row = (element as any).approvalRequests[0];
      expect(row.status).to.equal('pending');
      expect(row.my_decision).to.equal('approved');
      expect(row.resolved_at).to.equal(null);
      expect((element as any).waitingRequests).to.deep.equal([]);
      window.history.replaceState(null, '', '?');
    });

    it('hides the answer field when free text is not allowed', async () => {
      const { panel } = await questionPanel({ allow_free_text: false });

      expect(panel.shadowRoot.querySelector('.answer-input')).to.not.exist;
      expect(
        panel.shadowRoot.querySelectorAll('.question-option').length
      ).to.equal(2);
    });

    it('leaves non-question requests unchanged (no inline answer UI)', async () => {
      const element = await renderList([baseRequest()]);

      expect(element.shadowRoot?.querySelector('question-answer-panel')).to.not
        .exist;
      expect(element.shadowRoot?.querySelector('.approval-item')).to.exist;
      expect(element.shadowRoot?.textContent).to.contain('Details');
    });
  });
  it('leads a changed call to its page, alone and in bulk', async () => {
    const element = await renderList([
      baseRequest({
        id: 'changed',
        tool_name: 'create_refund',
        expires_at: inMinutes(10),
        arguments_version: 1,
        argument_changes: [
          {
            name: 'amount',
            before: 120,
            after: 80,
            added: false,
            removed: false,
          },
        ],
        argument_history: [{ version: 1, by_name: 'Jane Doe', changes: [] }],
      }),
    ]);
    const root = element.shadowRoot!;
    expect(root.querySelector('.row-approve')).to.not.exist;
    expect(root.querySelector('list-select-checkbox')).to.not.exist;
    expect((element as any).selectableRequests).to.be.empty;
    expect(root.querySelector('.changed-line')!.textContent).to.equal(
      'Jane Doe changed amount'
    );
    expect(root.textContent).to.contain('Review changes');
  });
  describe('a request that carries an answer form', () => {
    const formRequest = (overrides: Record<string, unknown> = {}) =>
      questionRequest({
        question: 'Which findings do you waive?',
        question_items: [
          { id: 'CVE-1', title: 'curl 8.4.0' },
          { id: 'CVE-2', title: 'requests 2.31.0' },
          { id: 'CVE-3', title: 'urllib3 2.0.7' },
          { id: 'CVE-4', title: 'jinja2 3.1.2' },
        ],
        question_schema: {
          type: 'object',
          properties: {
            waived: { type: 'array', title: 'Findings to waive' },
          },
          required: ['waived'],
        },
        has_answer_form: true,
        ...overrides,
      });

    it('says how big the job is instead of showing the form in a row', async () => {
      const element = await renderList([formRequest()]);

      const summary = element.shadowRoot?.querySelector('.form-summary');
      expect(summary, 'expected a form summary line').to.exist;
      expect(summary?.textContent).to.contain('4 items to pick from');
      expect(summary?.textContent).to.contain('1 field to fill in');
      expect(summary?.querySelector('a')?.getAttribute('href')).to.equal(
        '/console/approval/ar-1'
      );
      // The inline panel would offer an answer box for a question that needs
      // a form, which is the shortcut this feature exists to remove.
      expect(element.shadowRoot?.querySelector('question-answer-panel')).to.not
        .exist;
    });

    it('offers no row Approve and cannot be picked for a bulk decision', async () => {
      const element = await renderList([formRequest()]);

      expect(element.shadowRoot?.querySelector('.row-approve')).to.not.exist;
      expect(element.shadowRoot?.querySelector('list-select-checkbox')).to.not
        .exist;
    });

    it('does not include a form-bearing request_approval in Select all', async () => {
      const element = await renderList([
        baseRequest({
          id: 'plain',
          tool_name: 'write_file',
          expires_at: inMinutes(10),
        }),
        baseRequest({
          id: 'form-approval',
          tool_name: 'request_approval',
          has_answer_form: true,
          question_schema: {
            type: 'object',
            properties: {
              waived: { type: 'array', title: 'Findings to waive' },
            },
            required: ['waived'],
          },
          expires_at: inMinutes(10),
        }),
      ]);

      expect(
        element.shadowRoot?.querySelectorAll('list-select-checkbox').length,
        'only the plain request offers a row checkbox'
      ).to.equal(1);
      (element as any).selection.toggleAll(true);
      await element.updateComplete;
      await nextFrame();
      expect((element as any).selectedIds).to.deep.equal(['plain']);
    });
  });

  describe('bulk decisions', () => {
    function rows(element: ApprovalsView) {
      return Array.from(
        element.shadowRoot?.querySelectorAll('.approval-item') ?? []
      ) as HTMLElement[];
    }

    function checkboxes(element: ApprovalsView) {
      return Array.from(
        element.shadowRoot?.querySelectorAll('list-select-checkbox') ?? []
      ) as HTMLElement[];
    }

    function bulkBar(element: ApprovalsView) {
      return element.shadowRoot?.querySelector('list-bulk-bar') as HTMLElement;
    }

    async function pressBarButton(element: ApprovalsView, action: string) {
      const button = await bulkActionButton(bulkBar(element), action);
      button!.click();
    }

    async function select(element: ApprovalsView, ids: string[]) {
      for (const id of ids) {
        (element as any).selection.toggle(id);
      }
      await element.updateComplete;
      await nextFrame();
    }

    function batchCall() {
      return fetchStub
        .getCalls()
        .find((c) => String(c.args[0]).includes('/decide-batch'));
    }

    function confirmDialogElement() {
      return document.querySelector('confirm-dialog');
    }

    async function agree() {
      await waitUntil(() => !!confirmDialogElement(), 'no confirm dialog');
      (
        confirmDialogElement()!.shadowRoot?.querySelector(
          '[data-testid="confirm-dialog-confirm"]'
        ) as HTMLElement
      ).click();
    }

    it('offers a checkbox on waiting rows only', async () => {
      const element = await renderList([
        baseRequest({ id: 'waiting', expires_at: inMinutes(10) }),
        baseRequest({
          id: 'done',
          status: 'approved',
          resolved_at: new Date().toISOString(),
        }),
        questionRequest({ id: 'question', expires_at: inMinutes(10) }),
      ]);

      const boxes = checkboxes(element);
      expect(boxes.length, 'one checkbox, on the decidable row').to.equal(1);
      expect(boxes[0].getAttribute('item-id')).to.equal('waiting');
      expect(
        rows(element).filter((row) => row.dataset.selectionId).length
      ).to.equal(1);
    });

    it('shows the bar with a count only once something is selected', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
        baseRequest({ id: 'ar-2', expires_at: inMinutes(20) }),
      ]);

      const bar = bulkBar(element);
      expect(
        getComputedStyle(bar).visibility,
        'the bar holds the heading row without showing at zero selected'
      ).to.equal('hidden');
      expect(
        element.shadowRoot?.querySelector('.group-header h2')?.textContent
      ).to.contain('Waiting for you');

      await select(element, ['ar-1', 'ar-2']);
      expect(bulkCountText(bar)).to.equal('2 selected');
      expect(getComputedStyle(bar).visibility).to.equal('visible');
      expect(
        bar.shadowRoot?.querySelector('.bulk-bar')?.getAttribute('role')
      ).to.equal('toolbar');
    });

    it('never moves the requests when a selection comes and goes', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
        baseRequest({ id: 'ar-2', expires_at: inMinutes(20) }),
      ]);
      const listTop = () =>
        element
          .shadowRoot!.querySelector('.approval-list')!
          .getBoundingClientRect().top;

      const before = listTop();
      await select(element, ['ar-1']);
      expect(listTop(), 'first pick pushed the rows down').to.equal(before);

      await select(element, ['ar-2']);
      expect(listTop(), 'the second pick moved the rows').to.equal(before);

      (element as any).selection.clear();
      await element.updateComplete;
      await nextFrame();
      expect(listTop(), 'clearing moved the rows back up').to.equal(before);
      expect(
        element.shadowRoot?.querySelector('.group-header h2')?.textContent
      ).to.contain('Waiting for you');
    });

    it('offers only what every selected request still offers', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(2) }),
        baseRequest({ id: 'ar-2', expires_at: inMinutes(30) }),
      ]);

      await select(element, ['ar-1', 'ar-2']);
      const ids = () =>
        ((element as any).bulkActions as Array<{ id: string }>).map(
          (action) => action.id
        );
      expect(ids()).to.deep.equal(['approve', 'deny']);

      // ar-1 has run out of time. The bar is the intersection of what the
      // selected rows offer (src/actions/approval-actions.ts), so it empties
      // rather than offering a decision one of them can no longer take.
      (element as any).nowMs = Date.now() + 5 * 60_000;
      expect(ids()).to.deep.equal([]);
    });

    it('approves the selection with one call after naming the requests', async () => {
      const element = await renderList([
        baseRequest({
          id: 'ar-1',
          tool_name: 'write_file',
          expires_at: inMinutes(10),
        }),
        baseRequest({
          id: 'ar-2',
          tool_name: 'run_tests',
          expires_at: inMinutes(20),
        }),
      ]);

      await select(element, ['ar-1', 'ar-2']);
      await pressBarButton(element, 'approve');

      await waitUntil(() => !!confirmDialogElement(), 'no confirm dialog');
      const dialog = confirmDialogElement()!.shadowRoot!;
      expect(dialog.querySelector('sl-dialog')?.getAttribute('label')).to.equal(
        'Approve 2 requests?'
      );
      const dialogText = dialog.textContent ?? '';
      expect(dialogText).to.contain('write_file');
      expect(dialogText).to.contain('run_tests');
      expect(batchCall(), 'decided before the operator agreed').to.be.undefined;

      await agree();
      await waitUntil(() => !!batchCall(), 'no batch call');

      const body = bodyOf(batchCall()!);
      expect(body.ids).to.deep.equal(['ar-1', 'ar-2']);
      expect(body.approved).to.be.true;
      expect(
        fetchStub
          .getCalls()
          .filter((c) => String(c.args[0]).includes('/approve')).length,
        'a batch must not also send per row calls'
      ).to.equal(0);

      await waitUntil(
        () =>
          (element as any).approvalRequests.every(
            (r: any) => r.status === 'approved'
          ),
        'rows were not marked approved'
      );
      expect((element as any).selectedIds).to.deep.equal([]);
    });

    it('denies the selection with one call, confirming first', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);

      await select(element, ['ar-1']);
      await pressBarButton(element, 'deny');

      await waitUntil(() => !!confirmDialogElement(), 'no confirm dialog');
      expect(
        confirmDialogElement()!
          .shadowRoot!.querySelector('sl-dialog')
          ?.getAttribute('label')
      ).to.equal('Deny 1 request?');
      expect(batchCall(), 'denied without confirming').to.be.undefined;

      await agree();
      await waitUntil(() => !!batchCall(), 'no batch call');
      expect(bodyOf(batchCall()!).approved).to.be.false;
    });

    it('keeps only the requests the server refused selected', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
        baseRequest({ id: 'ar-2', expires_at: inMinutes(20) }),
      ]);
      batchOutcomes = {
        'ar-2': { id: 'ar-2', ok: false, error: 'Request already expired' },
      };

      await select(element, ['ar-1', 'ar-2']);
      await pressBarButton(element, 'approve');
      await agree();
      await waitUntil(() => !!batchCall(), 'no batch call');
      await waitUntil(
        () => (element as any).selectedIds.length === 1,
        'the failure was not kept for a retry'
      );

      expect((element as any).selectedIds).to.deep.equal(['ar-2']);
      const toasts = Array.from(document.querySelectorAll('sl-alert'));
      const toast = toasts[toasts.length - 1];
      expect(toast?.textContent ?? '').to.contain('1 request approved');
      expect(toast?.textContent ?? '').to.contain('Request already expired');
    });

    it('does not mark an expired pending result as approved', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(10) }),
      ]);
      batchOutcomes = {
        'ar-1': {
          id: 'ar-1',
          ok: true,
          status: 'expired',
          error: 'Request already expired',
        },
      };

      await select(element, ['ar-1']);
      await pressBarButton(element, 'approve');
      await agree();
      await waitUntil(() => !!batchCall(), 'no batch call');
      await waitUntil(() => {
        const toasts = Array.from(document.querySelectorAll('sl-alert'));
        const toast = toasts[toasts.length - 1];
        return (toast?.textContent ?? '').includes('Request already expired');
      }, 'no expired toast');

      expect((element as any).approvalRequests[0].status).to.not.equal(
        'approved'
      );
    });

    it('drops a row from the selection when it leaves the page', async () => {
      const element = await renderList([
        baseRequest({
          id: 'ar-1',
          tool_name: 'write_file',
          expires_at: inMinutes(10),
        }),
        baseRequest({
          id: 'ar-2',
          tool_name: 'run_tests',
          expires_at: inMinutes(20),
        }),
      ]);

      await select(element, ['ar-1', 'ar-2']);
      expect((element as any).selectedIds.length).to.equal(2);

      (element as any).toolFilter = 'write_file';
      (element as any).applyFilters();
      await element.updateComplete;

      expect((element as any).selectedIds).to.deep.equal(['ar-1']);
      expect(
        element.shadowRoot!.querySelector('.results-count')?.textContent
      ).to.contain('1 waiting in this view');
    });

    it('extends the selection with shift and X and clears it with Escape', async () => {
      const element = await renderList([
        baseRequest({ id: 'ar-1', expires_at: inMinutes(5) }),
        baseRequest({ id: 'ar-2', expires_at: inMinutes(10) }),
        baseRequest({ id: 'ar-3', expires_at: inMinutes(15) }),
      ]);

      const press = (key: string, shiftKey = false) => {
        const focused = element.shadowRoot?.querySelector<HTMLElement>(
          '.approval-item[tabindex="0"]'
        ) as HTMLElement;
        focused.dispatchEvent(
          new KeyboardEvent('keydown', {
            key,
            shiftKey,
            bubbles: true,
            composed: true,
          })
        );
        return element.updateComplete;
      };

      await press('j');
      await press('x');
      await press('j');
      await press('j');
      await press('X', true);
      expect((element as any).selectedIds).to.deep.equal([
        'ar-1',
        'ar-2',
        'ar-3',
      ]);

      await press('Escape');
      expect((element as any).selectedIds).to.deep.equal([]);
    });
  });

  describe('configure approvals menu', () => {
    it('sends each item to the tools tab it names', async () => {
      const element = await renderList([baseRequest({ id: 'ar-1' })]);

      const items = Array.from(
        element.shadowRoot!.querySelectorAll('sl-menu-item')
      ).map((item) => ({
        text: (item.textContent || '').replace(/\s+/g, ' ').trim(),
        href: item.getAttribute('data-href'),
      }));

      expect(
        element
          .shadowRoot!.querySelector(
            'sl-button[href="/console/inbox/approval-routes"]'
          )
          ?.textContent?.trim()
      ).to.equal('Approval routes');
      // Both tools items used to open /console/tools and land on whichever
      // tab was open last, so one of them always looked broken.
      expect(
        items.find((item) => item.text.includes('MCP tool access'))?.href
      ).to.equal('/console/tools?tab=mcp');
      expect(
        items.find((item) => item.text.includes('Native tool approvals'))?.href
      ).to.equal('/console/tools?tab=native');
    });

    it('navigates when an item is clicked', async () => {
      const element = await renderList([baseRequest({ id: 'ar-1' })]);
      const item = Array.from(
        element.shadowRoot!.querySelectorAll('sl-menu-item')
      ).find(
        (candidate) =>
          candidate.getAttribute('data-href') === '/console/tools?tab=mcp'
      )!;

      const go = sinon.stub(Router, 'go');
      try {
        // The attributes alone would still read correctly with the handler
        // unwired, so the click is what proves the menu goes anywhere.
        item.click();
        expect(go.calledOnceWith('/console/tools?tab=mcp')).to.be.true;
      } finally {
        go.restore();
      }
    });
  });

  describe('server paging', () => {
    /** Approved rows, newest first, starting at `skip`. */
    function pageAt(skip: number, count: number, toolName = 'example_tool') {
      return Array.from({ length: count }, (_unused, index) =>
        baseRequest({
          id: `ar-${skip + index}`,
          tool_name: toolName,
          status: 'approved',
          requested_at: new Date(
            Date.now() - (skip + index) * 60_000
          ).toISOString(),
          resolved_at: new Date(
            Date.now() - (skip + index) * 60_000 + 30_000
          ).toISOString(),
        })
      );
    }

    const STATS = {
      total: 40000,
      pending: 1,
      approved: 32000,
      declined: 4000,
      expired: 2000,
      cancelled: 1999,
      human_approved: 30000,
      human_declined: 4000,
      auto_approved_by_bypass: 2000,
      avg_response_minutes: 7,
      tools: ['example_tool', 'needle_tool'],
    };

    /** The list endpoint with `X-Total-Count`, and the stats endpoint. */
    function stubServer(total: number) {
      fetchStub = sinon
        .stub(window, 'fetch')
        .callsFake(async (input: RequestInfo | URL) => {
          const url = new URL(String(input), window.location.origin);
          const json = (data: unknown, headers: Record<string, string> = {}) =>
            new Response(JSON.stringify(data), {
              status: 200,
              headers: { 'Content-Type': 'application/json', ...headers },
            });
          if (url.pathname.endsWith('/approval-requests/stats')) {
            return json(STATS);
          }
          if (url.pathname.endsWith('/approval-requests')) {
            if (url.searchParams.get('status') === 'pending') {
              return json([baseRequest({ id: 'waiting-1' })], {
                'X-Total-Count': '1',
              });
            }
            const skip = Number(url.searchParams.get('skip') ?? 0);
            const limit = Number(url.searchParams.get('limit') ?? 25);
            return json(pageAt(skip, Math.min(limit, total - skip)), {
              'X-Total-Count': String(total),
            });
          }
          return json({});
        });
    }

    function listCalls(): URLSearchParams[] {
      return fetchStub
        .getCalls()
        .map((call) => new URL(String(call.args[0]), window.location.origin))
        .filter((url) => url.pathname.endsWith('/approval-requests'))
        .map((url) => url.searchParams);
    }

    async function mountView() {
      const element = (await fixture(
        html`<approvals-view></approvals-view>`
      )) as ApprovalsView;
      await waitUntil(() => !(element as any).loading, 'did not load');
      await element.updateComplete;
      return element;
    }

    it('opens on Pending and does not load the history', async () => {
      stubServer(60);
      const element = await mountView();
      expect((element as any).statusFilter).to.equal('pending');
      expect(listCalls().map((params) => params.get('status'))).to.deep.equal([
        'pending',
      ]);
      expect(element.shadowRoot!.querySelector('table-pagination')).to.equal(
        null
      );
      // The strip counts the whole account, from the server.
      const strip = element.shadowRoot!.querySelector('.stat-strip')!;
      // Compact at 1000 and above, exact in the title (U-01).
      expect(strip.textContent!.replace(/\s+/g, ' ')).to.contain(
        '40K requests'
      );
      // Auto-approved calls never waited for a person: they are their own
      // figure, not part of "approved" (governance-4).
      expect(strip.textContent!.replace(/\s+/g, ' ')).to.contain(
        '30K approved'
      );
      expect(strip.textContent!.replace(/\s+/g, ' ')).to.contain(
        '2K auto-approved'
      );
      expect(
        strip.querySelector('strong[title="40,000"]'),
        'exact total in the title'
      ).to.exist;
      expect(strip.textContent).to.not.contain('Last');
    });

    it('pages the history on the server with the shared pager', async () => {
      window.history.replaceState(null, '', '?status=all');
      stubServer(60);
      const element = await mountView();
      const history = () =>
        listCalls().filter((params) => params.get('status') !== 'pending');
      expect(history().at(-1)!.get('skip')).to.equal('0');
      expect(history().at(-1)!.get('limit')).to.equal('25');
      expect(history().at(-1)!.has('status')).to.be.false;
      const pager = element.shadowRoot!.querySelector(
        'table-pagination'
      ) as HTMLElement & { updateComplete: Promise<unknown> };
      await pager.updateComplete;
      expect(
        pager.shadowRoot!.querySelector('.range')!.textContent!.trim()
      ).to.equal('1-25 of 60 requests');
      expect(
        element
          .shadowRoot!.querySelector('.results-count')!
          .textContent!.replace(/\s+/g, ' ')
      ).to.contain('60 requests match');

      pager.dispatchEvent(
        new CustomEvent('page-change', { detail: { pageIndex: 2 } })
      );
      await waitUntil(() => history().at(-1)!.get('skip') === '50');
      await waitUntil(
        () => (element as any).historyRequests.length === 10,
        'last page'
      );
      expect((element as any).historyRequests[0].id).to.equal('ar-50');
    });

    it('re-reads the account counts after a decision', async () => {
      stubServer(60);
      const element = await mountView();
      const statsCalls = () =>
        fetchStub
          .getCalls()
          .filter((call) => String(call.args[0]).endsWith('/stats')).length;
      const before = statsCalls();
      (element as any).applyResolution('waiting-1', { status: 'approved' });
      await waitUntil(() => statsCalls() === before + 1, 'stats re-read');
    });

    for (const filter of [
      'all',
      'pending',
      'approved',
      'declined',
      'expired',
      'cancelled',
    ]) {
      it(`keeps the classic ${filter} status and query`, async () => {
        history.replaceState(null, '', '?status=' + filter + '&q=a%26b');
        stubServer(1);
        const element = await mountView();
        expect((element as any).statusFilter).to.equal(filter);
        expect(listCalls().at(-1)!.get('status')).to.equal(
          filter === 'all' ? null : filter
        );
        expect(listCalls().at(-1)!.get('q')).to.equal('a&b');
      });
    }

    for (const path of ['/console/approvals', '/console/inbox/approvals']) {
      it(`opens Decided at ${path} and follows query changes and Back`, async () => {
        const address =
          path + '?status=%20DeCiDeD%20&tool=example_tool&q=a%26b#history';
        history.replaceState(null, '', address);
        stubServer(60);
        const element = await mountView();
        const root = element.shadowRoot!;
        const status = () =>
          root
            .querySelector('sl-select[label="Status"]')
            ?.getAttribute('value');
        expect(status()).to.equal('decided');
        expect(listCalls().at(-1)!.get('status')).to.equal('decided');
        expect(listCalls().at(-1)!.get('tool_name')).to.equal('example_tool');
        expect(listCalls().at(-1)!.get('q')).to.equal('a&b');
        expect(root.querySelector('.approval-item.pending')).to.be.null;
        expect(root.querySelector('.approval-item.approved')).to.exist;
        expect(location.hash).to.equal('#history');
        history.replaceState(null, '', path + '?status=denied');
        window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
        await element.updateComplete;
        expect(status()).to.equal('declined');
        history.replaceState(null, '', address);
        window.dispatchEvent(new PopStateEvent('popstate'));
        await element.updateComplete;
        expect(status()).to.equal('decided');
      });
    }

    it('keeps Decided when switching a direct approvals bookmark to classic', async () => {
      history.replaceState(null, '', '/console/approvals?state=decided&q=test');
      stubServer(60);
      const element = await mountView();
      expect(listCalls().at(-1)!.get('status')).to.equal('decided');
      (element as any).handleStatusFilterChange({
        target: { value: 'pending' },
      });
      expect(location.search).to.equal('?q=test');
    });

    it('reads ?status=denied as the Denied filter instead of failing', async () => {
      window.history.replaceState(null, '', '?status=denied');
      stubServer(60);
      const element = await mountView();
      expect((element as any).statusFilter).to.equal('declined');
      expect(listCalls().at(-1)!.get('status')).to.equal('declined');
      expect((element as any).error).to.not.be.ok;
    });

    for (const query of ['status=decided', 'state=decided', 'tab=decided']) {
      it('shows history for a Decided bookmark with ' + query, async () => {
        window.history.replaceState(null, '', '?' + query + '&q=notes#history');
        stubServer(60);
        const element = await mountView();
        expect((element as any).statusFilter).to.equal('decided');
        expect(listCalls().at(-1)!.get('status')).to.equal('decided');
        expect(location.hash).to.equal('#history');
        (element as any).handleStatusFilterChange({
          target: { value: 'pending' },
        });
        expect(location.search + location.hash).to.equal('?q=notes#history');
      });
    }

    it('falls back to Pending for a status it does not know', async () => {
      window.history.replaceState(null, '', '?status=bogus');
      stubServer(60);
      const element = await mountView();
      expect((element as any).statusFilter).to.equal('pending');
    });

    it('sends status, tool and search to the server and restarts at page one', async () => {
      window.history.replaceState(
        null,
        '',
        '?status=approved&tool=needle_tool'
      );
      stubServer(60);
      const element = await mountView();
      (element as any).goToHistoryPage(1);
      await waitUntil(() => listCalls().at(-1)!.get('skip') === '25');
      (element as any).handleSearchInput({
        target: { value: 'deploy' },
      } as unknown as CustomEvent);
      await waitUntil(() => listCalls().at(-1)!.get('q') === 'deploy');
      const last = listCalls().at(-1)!;
      expect(last.get('skip')).to.equal('0');
      expect(last.get('status')).to.equal('approved');
      expect(last.get('tool_name')).to.equal('needle_tool');
      // What is waiting is searched on the server too.
      const pending = listCalls().filter(
        (params) => params.get('status') === 'pending'
      );
      expect(pending.at(-1)!.get('q')).to.equal('deploy');
    });
  });
});
